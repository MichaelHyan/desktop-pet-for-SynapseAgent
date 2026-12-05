# -*- coding: utf-8 -*-
'''
提示词组装：只读本插件的 `prompt.md`。
================================================================
**架构约定（不可变）**：桌宠的整份系统提示词就是 `prompt.md` 展开后的文本，
不从后端 `prompt_loader/` 读任何东西、也不与后端预设拼接。

早先的实现是「后端基线（persona+skills+extra）+ 桌宠追加段」，理由是怕
覆写之后丢掉后端自带的工具规范。但那样有两个实际代价：

  * 提示词随后端预设变动而漂移，同一只桌宠在不同仓库状态下说话不一样；
  * 基线动辄上万字，覆写时整包塞进会话，成本和不确定性都高。

现在统一到 `prompt.md` 一份文件：改性格、改规程、改清单，只看这一个文件。
它里面允许出现的占位符只有下面五个，全部来自本插件的配置：

    {{NAME}}      pet.name
    {{PERSONA}}   animations.json 的 whisperPrompt
    {{SKILLS}}    prompt.skills 列出的技能正文
    {{ACTIONS}}   categories 下的动作清单
    {{MEMES}}     表情包清单

除这五个之外，文件内容**原样进入提示词**，不做任何拼接或改写。

写入约束：本文件的源码里**不出现工具调用标签的字面量**（会被指令层拦截），
需要时一律用拼接构造。
'''

from __future__ import annotations

import os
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


# ---------------------------------------------------------------- 读取
def _plugin_root() -> str:
    '''插件目录（本文件上两级）。'''
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
def build_prompt(cfg: PetConfig) -> str:
    '''
    组装整份提示词：`prompt.md` + 配置占位符，不再读后端基线。

    @param cfg: 成品配置
    @returns: 完整系统提示词；模板缺失时退回内置简版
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


def apply_overwrite(client: BackendClient, cfg: PetConfig, prompt: Optional[str] = None) -> bool:
    '''
    把整份提示词装进后端会话（`#bot prompt PROMPTOVERWRITE <全文>`）。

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
    一只宠物持有的提示词工具：**组装一次，之后固定不变**。

    配置被「重载配置」换掉时才需要 `refresh()` 清缓存重新组装。
    '''

    def __init__(self, cfg: PetConfig) -> None:
        self.cfg = cfg
        self._cached: Optional[str] = None

    def text(self) -> str:
        '''组装（或取缓存的）整份提示词。'''
        if self._cached is None:
            self._cached = build_prompt(self.cfg)
        return self._cached

    def refresh(self) -> None:
        '''配置变了：清缓存，下次重新组装。'''
        self._cached = None

    def summary(self) -> Dict[str, Any]:
        '''提示词构成摘要（自检 / 预览用）。'''
        text = self.text()
        return {
            'file': self.cfg.prompt_append_file,
            'chars': len(text),
            'skillsChars': len(build_skills_block(self.cfg)),
            'actions': len(build_actions_block(self.cfg).split('、')) if build_actions_block(self.cfg) else 0,
            'memes': len(build_memes_block(self.cfg).split('、')) if build_memes_block(self.cfg) else 0,
        }

    def apply(self, client: BackendClient) -> bool:
        '''
        把提示词装进后端（仅在 overwriteEnabled 为真且用户确认后调用）。

        @returns: True = 已投递
        '''
        return apply_overwrite(client, self.cfg, self.text())


#: 模板缺失时的兜底（比 prompt.md 短，但包含全部关键约定）
_FALLBACK_APPEND = (
    '# 桌宠补充说明\n\n'
    '你是主人桌面上的桌宠「'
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