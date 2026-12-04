# -*- coding: utf-8 -*-
'''
提示词组装：基线（后端预设）+ 桌宠追加段。
================================================================
**这是本插件最容易出错的一处，先说清为什么这样设计。**

后端 `prompt_loader/prompt.py::load()` 的逻辑是：

    if prp[:15] == 'PROMPTOVERWRITE':
        return prp[15:].strip()      # 彻底替换，一行预设都不加载

也就是说覆写是**全量替换**。如果只送一份自写的桌宠模板，后端的
`skill_modify.md`（全部工具指令规范：读文件、跑命令、技能、MCP…）
与 `extra/agent_modify.md`（工作模式、代码协助规则）就**全部丢失**，
桌宠发一句碎碎念之后，用户在 CLI 里就只剩一个会聊天的空壳。

所以正确做法是「**基线 + 追加**」：

    完整提示词 = persona + skills + extra        ← 后端当前预设，一字不改
               + 桌宠人设段
               + 触发词规程 + 技能用法 + 动作/配图表

基线从 `prompt_loader/` 现读，预设名由 `config.json` 的 `prompt.basePreset`
指定（默认 `agent_modify`）。读不到基线时退回纯追加段，并在自检里告警——
宁可少一段人设，也不能把工具能力弄没。

**占位符必须复刻后端的替换规则**，否则会把 `{config['base_path']}`
原样送进提示词。后端做的是：

    skills_text.replace("{config['base_path']}", base_path)
               .replace("{platform.system()}", platform.system())

本模块照抄这两条。

写入约束：本文件的源码里**不出现工具调用标签的字面量**（会被指令层拦截），
需要时一律用拼接构造。
'''

from __future__ import annotations

import json
import os
import platform
from typing import Any, Dict, List, Optional

from . import menu as menu_mod
from .client import BackendClient
from .config import PetConfig

#: 后端认识的人设覆写标记（见 prompt_loader/prompt.py：前 15 字符是它）
OVERWRITE_FLAG = 'PROMPTOVERWRITE'

#: 覆写指令前缀（CNMD 的 #bot prompt 分支）
OVERWRITE_PREFIX = '#bot prompt '

#: 追加段模板里的占位符
_TOKEN_NAME = '{{NAME}}'
_TOKEN_PERSONA = '{{PERSONA}}'
_TOKEN_SKILLS = '{{SKILLS}}'
_TOKEN_ACTIONS = '{{ACTIONS}}'
_TOKEN_MEMES = '{{MEMES}}'


# ---------------------------------------------------------------- 基线读取
def _plugin_root() -> str:
    '''插件目录（本文件上两级）。'''
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_base_dir(cfg: PetConfig) -> str:
    '''
    基线根目录（SynapseAgent 根，含 prompt_loader/）。

    @param cfg: 成品配置（`prompt.baseDir` 相对插件目录）
    @returns: 绝对路径
    '''
    raw = cfg.prompt_base_dir or '../..'
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return os.path.normpath(os.path.join(_plugin_root(), raw))


def _read_text(path: str) -> str:
    '''读文本；不存在或读失败返回空串。'''
    if not path or not os.path.isfile(path):
        return ''
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except Exception as e:  # noqa: BLE001
        print('[dsh-pet] 读取失败 %s: %s' % (os.path.basename(path), e))
        return ''


def _load_backend_config(root: str) -> Dict[str, Any]:
    '''
    读后端的 `config/config.json`，主要为了拿 `base_path` 做占位符替换。

    @param root: SynapseAgent 根
    @returns: 字典；读不到返回空字典
    '''
    path = os.path.join(root, 'config', 'config.json')
    text = _read_text(path)
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _apply_placeholders(text: str, base_path: str) -> str:
    '''
    复刻后端 prompt.py 的占位符替换。

    后端用两个罕见的字面量做替换目标，这里必须完全一致：
      `{config['base_path']}` → 实际仓库路径
      `{platform.system()}`   → Windows / Linux / Darwin

    @param text: 原文
    @param base_path: 后端 base_path
    @returns: 替换后的文本
    '''
    if not text:
        return text
    key_base = '{config' + "['base_path']}"
    key_platform = '{platform.system()}'
    return text.replace(key_base, base_path).replace(key_platform, platform.system())


def load_base_prompt(cfg: PetConfig) -> str:
    '''
    拼出后端当前的预设提示词（persona + skills + extra）。

    @param cfg: 成品配置
    @returns: 基线全文；没有可用的基线时返回空串
    '''
    preset_name = (cfg.prompt_base_preset or '').strip()
    if not preset_name:
        return ''

    root = _resolve_base_dir(cfg)
    loader = os.path.join(root, 'prompt_loader')
    cfg_path = os.path.join(loader, 'config.json')
    text = _read_text(cfg_path)
    if not text:
        print('[dsh-pet] 基线缺失：%s 读不到（提示词将只有追加段）' % cfg_path)
        return ''
    try:
        presets = json.loads(text)
    except Exception as e:  # noqa: BLE001
        print('[dsh-pet] 基线预设解析失败: %s' % e)
        return ''
    preset = presets.get(preset_name) if isinstance(presets, dict) else None
    if not isinstance(preset, dict):
        print('[dsh-pet] 基线里没有预设 %r（可选：%s）'
              % (preset_name, '、'.join(presets.keys()) if isinstance(presets, dict) else '无'))
        return ''

    backend_cfg = _load_backend_config(root)
    base_path = str(backend_cfg.get('base_path') or '')

    parts: List[str] = []
    for seg in ('persona', 'skills', 'extra'):
        name = preset.get(seg)
        if not name or name == 'none':
            continue
        body = _read_text(os.path.join(loader, seg, str(name) + '.md'))
        if body.strip():
            parts.append(_apply_placeholders(body, base_path).strip())
    if not parts:
        print('[dsh-pet] 基线预设 %r 的三段全为空' % preset_name)
        return ''
    return '\n\n'.join(parts)


def base_prompt_summary(cfg: PetConfig) -> Dict[str, Any]:
    '''
    基线诊断信息（自检与预览用）。

    @param cfg: 成品配置
    @returns: {preset, root, chars, ok, segs}
    '''
    root = _resolve_base_dir(cfg)
    loader = os.path.join(root, 'prompt_loader')
    preset_name = (cfg.prompt_base_preset or '').strip()
    info: Dict[str, Any] = {
        'preset': preset_name,
        'root': root,
        'loader': loader,
        'chars': 0,
        'ok': False,
        'segs': [],
    }
    if not preset_name:
        return info
    text = _read_text(os.path.join(loader, 'config.json'))
    if not text:
        return info
    try:
        presets = json.loads(text)
    except Exception:  # noqa: BLE001
        return info
    preset = presets.get(preset_name) if isinstance(presets, dict) else None
    if not isinstance(preset, dict):
        return info
    for seg in ('persona', 'skills', 'extra'):
        name = preset.get(seg)
        if not name or name == 'none':
            continue
        path = os.path.join(loader, seg, str(name) + '.md')
        body = _read_text(path)
        info['segs'].append({'seg': seg, 'name': name, 'chars': len(body), 'exists': bool(body)})
        info['chars'] += len(body)
    info['ok'] = info['chars'] > 0
    return info


# ---------------------------------------------------------------- 技能与清单
def _strip_frontmatter(text: str) -> str:
    '''
    去掉 markdown 的 YAML 头（`---` 包起来的那一段）。

    @param text: 文件原文
    @returns: 正文；没有 YAML 头时原样返回
    '''
    if not text.startswith('---'):
        return text
    end = text.find('\n---', 3)
    if end < 0:
        return text
    return text[end + 4:].lstrip('\n')


def _truncate(text: str, limit: int) -> str:
    '''
    按字数上限截断，尽量停在整行边界。

    @param text: 原文
    @param limit: 上限字符数
    @returns: 截断后的文本
    '''
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text[:limit]
    nl = cut.rfind('\n')
    if nl > limit * 0.6:
        cut = cut[:nl]
    return cut.rstrip() + '\n（后略）'


def load_skill_text(cfg: PetConfig, name: str) -> str:
    '''
    读取一个技能的正文（去 YAML 头、按配置上限截断）。

    @param cfg: 成品配置（提供 skillDir 与字数上限）
    @param name: 技能文件名（不含 .md），如「天气查询」
    @returns: 正文；文件缺失或为空返回空串
    '''
    skill_dir = cfg.prompt_skill_dir
    if not os.path.isabs(skill_dir):
        skill_dir = os.path.normpath(os.path.join(_plugin_root(), skill_dir))
    path = os.path.join(skill_dir, name + '.md')
    body = _read_text(path)
    if not body:
        print('[dsh-pet] 技能文件缺失，跳过: %s' % path)
        return ''
    return _truncate(_strip_frontmatter(body).strip(), cfg.prompt_skill_char_limit)


def build_skills_block(cfg: PetConfig) -> str:
    '''
    把配置里列出的技能拼成「用法」段落。

    @param cfg: 成品配置
    @returns: 可直接嵌进提示词的文本；一个技能都读不到时返回空串
    '''
    parts: List[str] = []
    for name in cfg.prompt_skills:
        body = load_skill_text(cfg, name)
        if body:
            parts.append('### %s\n%s' % (name, body))
    return '\n\n'.join(parts)


def build_actions_block(cfg: PetConfig) -> str:
    '''可用动作清单（categories 下的动作，按 chat.animationLimit 截断）。'''
    if not cfg.chat_animation_enabled:
        return ''
    actions = menu_mod.animatable_actions(cfg.animations, cfg.chat_animation_limit)
    return '、'.join(actions)


def build_memes_block(cfg: PetConfig) -> str:
    '''可用表情包清单（按 chat.imageLimit 截断）。'''
    if not cfg.chat_image_enabled:
        return ''
    names = list(cfg.memes.keys())
    if cfg.chat_image_limit > 0:
        names = names[:cfg.chat_image_limit]
    return '、'.join(names)


# ---------------------------------------------------------------- 组装
def build_append(cfg: PetConfig) -> str:
    '''
    组装「桌宠追加段」（人设 + 触发词规程 + 技能 + 清单）。

    模板取插件目录的 `prompt.appendFile`；缺失时用内置简版。

    @param cfg: 成品配置
    @returns: 追加段全文（不含基线）
    '''
    path = cfg.prompt_append_file
    if not os.path.isabs(path):
        path = os.path.join(_plugin_root(), path)
    template = _read_text(path).strip() or _FALLBACK_APPEND

    persona = (cfg.whisper_prompt or '').strip() or '你是主人桌面上的桌宠，说话简短、亲切。'
    return (
        template.replace(_TOKEN_NAME, cfg.name)
        .replace(_TOKEN_PERSONA, persona)
        .replace(_TOKEN_SKILLS, build_skills_block(cfg) or '（当前未启用技能）')
        .replace(_TOKEN_ACTIONS, build_actions_block(cfg) or '（无）')
        .replace(_TOKEN_MEMES, build_memes_block(cfg) or '（无）')
    ).strip()


def build_prompt(cfg: PetConfig) -> str:
    '''
    组装整份统一提示词：基线在前，桌宠追加段在后。

    @param cfg: 成品配置
    @returns: 完整系统提示词
    '''
    base = load_base_prompt(cfg)
    append = build_append(cfg)
    if not base:
        return append
    return base + '\n\n' + _SEPARATOR + '\n\n' + append


#: 基线与追加段之间的分隔（让模型清楚「以下只是补充，上面的规则照旧」）
_SEPARATOR = '---\n\n（下面是桌宠补充说明。上文全部规则与工具能力**继续有效**，不要因为这段而忽略它们。）'


def apply_overwrite(client: BackendClient, cfg: PetConfig, prompt: Optional[str] = None) -> bool:
    '''
    把统一提示词装进后端会话（`#bot prompt PROMPTOVERWRITE <全文>`）。

    **会重置会话**：后端 set_prompt 会把 messages 换成只剩这份系统提示。
    所以只应由用户显式开启（`prompt.overwriteEnabled = true`）或手动点菜单触发。

    @param client: 后端客户端
    @param cfg: 成品配置
    @param prompt: 已组装的提示词；None 则现组
    @returns: True = 已投递；False = 后端不可用或投递失败
    '''
    body = prompt if prompt is not None else build_prompt(cfg)
    if not body:
        return False
    message = OVERWRITE_PREFIX + OVERWRITE_FLAG + ' ' + body
    try:
        ts = client.ask(message)
        return bool(ts)
    except Exception as e:  # noqa: BLE001
        print('[dsh-pet] 提示词覆写失败: %s' % e)
        return False


class PromptKit:
    '''
    一只宠物持有的提示词工具：按需组装一次，之后复用。

    配置可能被「重载配置」换掉，所以提供 `refresh()` 清缓存。
    '''

    def __init__(self, cfg: PetConfig) -> None:
        self.cfg = cfg
        self._cached: Optional[str] = None

    def text(self) -> str:
        '''组装（或取缓存的）统一提示词。'''
        if self._cached is None:
            self._cached = build_prompt(self.cfg)
        return self._cached

    def refresh(self) -> None:
        '''配置变了：清缓存，下次重新组装。'''
        self._cached = None

    def summary(self) -> Dict[str, Any]:
        '''提示词构成摘要（自检 / 预览用）。'''
        base_info = base_prompt_summary(self.cfg)
        append = build_append(self.cfg)
        return {
            'base': base_info,
            'appendChars': len(append),
            'totalChars': len(self.text()),
        }

    def apply(self, client: BackendClient) -> bool:
        '''
        把提示词装进后端（仅在 overwriteEnabled 为真且用户确认后调用）。

        @returns: True = 已投递
        '''
        return apply_overwrite(client, self.cfg, self.text())


#: 追加段模板缺失时的兜底（比 prompt.md 短，但包含全部关键约定）
_FALLBACK_APPEND = (
    '# 桌宠补充说明\n\n'
    '你在上面的 Agent 身份之外，**同时**是主人桌面上的桌宠「'
    + _TOKEN_NAME
    + '」。\n\n'
    + _TOKEN_PERSONA
    + '\n\n'
    '## 特殊标记\n\n'
    '收到 `（碎碎念）` 就回一句 20 字以内的日常话；\n'
    '收到 `（说梦话）` 就回一句含糊的梦话；\n'
    '收到 `（天气 城市）` 就查天气并一句话说出来；\n'
    '收到 `（黄历）` 就查今日黄历并一两句概括。\n'
    '不要反问，不要解释这些标记本身。\n\n'
    '## 技能用法\n\n'
    + _TOKEN_SKILLS
    + '\n\n## 表演与配图\n\n'
    '需要演动作时在回复末尾加 `[[anim:动作名]]`，一次最多一个，只能从这些里选：\n'
    + _TOKEN_ACTIONS
    + '\n\n需要配图时加 `[[meme:名称]]`，一次最多一张，只能从这些里选：\n'
    + _TOKEN_MEMES
)