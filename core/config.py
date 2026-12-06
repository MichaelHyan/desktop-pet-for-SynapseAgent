# -*- coding: utf-8 -*-
'''
配置装载：动画池（animations.json）+ 插件配置（config.json）。
================================================================
两份配置分工：
  * `animations.json` 由 tools/extract_anim_config.py 从 dsh-pet 的
    config.jsonc 提取，只读、与上游同构（动画池 / 权重 / 文案 / 表情包）。
  * `config.json` 是本插件自己的窗口、行为与提示词开关。

所有缺失字段都就地补默认值，坏值告警后回落——插件不该因为少写一个键就起不来。
'''

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from . import jsonc

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(BASE_DIR, 'assets')
WEBM_DIR = os.path.join(ASSETS_DIR, 'webm')
MEMES_DIR = os.path.join(ASSETS_DIR, 'memes')
PIC_DIR = os.path.join(ASSETS_DIR, 'pic')
SOUND_DIR = os.path.join(ASSETS_DIR, 'sound')
FONT_DIR = os.path.join(ASSETS_DIR, 'fonts')

ANIMATIONS_JSON = os.path.join(BASE_DIR, 'animations.json')
PLUGIN_JSON = os.path.join(BASE_DIR, 'config.json')

#: 插件默认配置：用户 config.json 里没写的键全部落在这里。
DEFAULT_PLUGIN: Dict[str, Any] = {
    'backend': {
        'url': 'http://127.0.0.1:56700/cnmd',
        'timeout': 15,
        'statePollSec': 2.0,
    },
    'pet': {
        'name': '蓝毛小女仆',
        'size': 462,
        'corner': 'top-right',
        'marginX': 24,
        'marginY': 100,
        'topmost': True,
        'clickSoundEnabled': True,
        'workStatusEnabled': True,
        'fixedEnabled': False,
        'dragEnabled': True,
        'bubbleSec': 10,
    },
    # 随机动画节流：以循环待机为主，隔 holdMinSec~holdMaxSec 秒才抽下一段随机动作。
    # enabled = false 时回到旧行为：上一段播完立刻抽下一段，连着不断。
    'randomAnim': {
        'enabled': True,
        'holdMinSec': 10,
        'holdMaxSec': 40,
    },
    'physics': {
        'gravity': 1400,
        'restitution': 0.78,
        'groundFriction': 2.5,
        'ceilingBounce': True,
        'throwPower': 1.0,
        'impactAnimEnabled': True,
        'flightTilt': True,
        'dragSpring': True,
    },
    'eventsRefreshSec': {
        'sleepTalk': 60,
    },
    # 提示词：整份就是插件根目录的 prompt.md，不与后端任何预设拼接。
    # 覆写默认关：`#bot prompt` 会把当前会话重置成只剩系统提示（截断会话）。
    'prompt': {
        'overwriteEnabled': False,
        # 提示词模板（相对插件目录）：这就是完整的系统提示词
        'appendFile': 'prompt.md',
        'skills': ['天气查询', '黄历'],
        'skillDir': '../../skills',
        'skillCharLimit': 1200,
        'features': ['weather', 'almanac'],
    },
    # 碎碎念：开关 / 周期 / 触发词集中在这一段（唯一入口）。
    # 旧字段 pet.whisperEnabled 与 eventsRefreshSec.whisper 已废弃，不再读取。
    'whisper': {
        'enabled': False,
        'intervalSec': 300,
        'trigger': '（碎碎念）',
    },
    'sleepTalk': {'trigger': '（说梦话）'},
    # 小功能的触发词模板（{arg} 会被替换成参数）
    'features': {
        'weather': {'label': '查天气', 'trigger': '（天气 {arg}）', 'argHint': '城市名'},
        'almanac': {'label': '看黄历', 'trigger': '（黄历）', 'argHint': ''},
    },
    'chat': {
        'animationEnabled': True,
        'animationLimit': 40,
        'imageEnabled': True,
        'imageLimit': 20,
    },
}

#: 动画池里「必须是数组」的键。
_ARRAY_POOLS = ('idle', 'turn', 'drag', 'clicks', 'impacts', 'baifan')


def _merge(base: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    '''深合并：user 覆盖 base，字典递归、其余整段替换。'''
    out = dict(base)
    for k, v in (user or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class PetConfig:
    '''
    一只宠物运行期需要的全部配置。

    `animations` 段与 dsh-pet 的 `Animations` 同构，`weights` / `texts` / `memes` 同理，
    视图层与状态机都从这里取值，不在别处 `json.load`。
    '''

    def __init__(self, plugin: Dict[str, Any], assets: Dict[str, Any]) -> None:
        self.plugin = plugin
        self.assets = assets

        pet = plugin.get('pet', {})
        self.name: str = str(pet.get('name') or '桌宠')
        self.size: int = max(80, int(pet.get('size') or 462))
        self.corner: str = str(pet.get('corner') or 'top-right')
        self.margin_x: int = int(pet.get('marginX') or 0)
        self.margin_y: int = int(pet.get('marginY') or 0)
        self.topmost: bool = bool(pet.get('topmost', True))
        self.click_sound_enabled: bool = bool(pet.get('clickSoundEnabled', True))
        self.work_status_enabled: bool = bool(pet.get('workStatusEnabled', True))
        self.fixed_enabled: bool = bool(pet.get('fixedEnabled', False))
        self.drag_enabled: bool = bool(pet.get('dragEnabled', True))
        self.bubble_sec: float = float(pet.get('bubbleSec') or 10)

        # —— 随机动画节流：循环待机为主，隔随机时间才播下一段随机动作
        ra = plugin.get('randomAnim', {})
        self.random_anim_enabled: bool = bool(ra.get('enabled', True))
        _lo = _positive_num(ra.get('holdMinSec'), 10)
        _hi = _positive_num(ra.get('holdMaxSec'), 40)
        self.random_hold_min: float = min(_lo, _hi)
        self.random_hold_max: float = max(_lo, _hi)

        phys = plugin.get('physics', {})
        self.gravity: float = float(phys.get('gravity', 1400))
        self.restitution: float = float(phys.get('restitution', 0.78))
        self.ground_friction: float = float(phys.get('groundFriction', 2.5))
        self.ceiling_bounce: bool = bool(phys.get('ceilingBounce', True))
        self.throw_power: float = float(phys.get('throwPower', 1.0))
        self.impact_anim_enabled: bool = bool(phys.get('impactAnimEnabled', True))
        self.flight_tilt: bool = bool(phys.get('flightTilt', True))
        self.drag_spring: bool = bool(phys.get('dragSpring', True))

        events = plugin.get('eventsRefreshSec', {})
        assets_events = assets.get('eventsRefreshSec', {}) or {}
        self.sleep_talk_sec: float = float(events.get('sleepTalk') or assets_events.get('sleepTalk') or 60)

        # —— 提示词：只读插件的 prompt.md，组装一次后固定不变
        prompt = plugin.get('prompt', {})
        self.prompt_overwrite_enabled: bool = bool(prompt.get('overwriteEnabled', False))
        self.prompt_append_file: str = str(prompt.get('appendFile') or 'prompt.md')
        self.prompt_skills: List[str] = _str_list(prompt.get('skills')) or ['天气查询', '黄历']
        self.prompt_skill_dir: str = str(prompt.get('skillDir') or '../../skills')
        self.prompt_skill_char_limit: int = max(300, int(prompt.get('skillCharLimit') or 1200))
        self.features: List[str] = _str_list(prompt.get('features')) or ['weather', 'almanac']

        # —— 碎碎念：开关 / 周期 / 触发词，只认 whisper 这一段
        whisper = plugin.get('whisper', {})
        self.whisper_enabled: bool = bool(whisper.get('enabled', False))
        self.whisper_sec: float = _positive_num(whisper.get('intervalSec'), 300)
        self.whisper_trigger: str = str(whisper.get('trigger') or '（碎碎念）')
        sleep_talk = plugin.get('sleepTalk', {})
        self.sleep_talk_trigger: str = str(sleep_talk.get('trigger') or '（说梦话）')

        # —— 小功能定义（键 = feature id）
        raw_features = plugin.get('features', {})
        self.feature_defs: Dict[str, Dict[str, str]] = {}
        if isinstance(raw_features, dict):
            for key in self.features:
                item = raw_features.get(key)
                if isinstance(item, dict):
                    self.feature_defs[key] = {
                        'label': str(item.get('label') or key),
                        'trigger': str(item.get('trigger') or '（%s {arg}）' % key),
                        'argHint': str(item.get('argHint') or ''),
                    }

        # —— 对话标记联动（动作 / 配图）
        chat = plugin.get('chat', {})
        self.chat_animation_enabled: bool = bool(chat.get('animationEnabled', True))
        self.chat_animation_limit: int = int(chat.get('animationLimit') or 0)
        self.chat_image_enabled: bool = bool(chat.get('imageEnabled', True))
        self.chat_image_limit: int = int(chat.get('imageLimit') or 0)

        anims = assets.get('animations') or {}
        self.animations: Dict[str, Any] = anims
        self.weights: Dict[str, Any] = assets.get('animationWeights') or {'idle': 10, 'turn': 5, 'move': 5}

        self.whisper_prompt: str = str(assets.get('whisperPrompt') or '')
        self.sleep_refuse_texts: List[str] = _str_list(assets.get('sleepRefuseTexts')) or [
            '我在睡觉，别烦我……',
            '唔……让我再睡一会儿。',
            '呼……呼……（装作没听见）',
        ]
        self.sleep_start_texts: List[str] = _str_list(assets.get('sleepStartTexts')) or ['好困……我先睡一会儿。']
        self.sleep_end_texts: List[str] = _str_list(assets.get('sleepEndTexts')) or ['唔……我醒了。']
        self.work_status_texts: List[List[str]] = [
            _str_list(row) for row in (assets.get('workStatusTexts') or []) if isinstance(row, list)
        ]
        self.memes: Dict[str, str] = {
            str(k): str(v) for k, v in (assets.get('memes') or {}).items() if isinstance(k, str)
        }

        # —— 动画池规范化：非数组/非字符串一律丢弃，避免坏配置把状态机带崩
        for key in _ARRAY_POOLS:
            anims[key] = _str_list(anims.get(key))
        moves = anims.get('moves') or {}
        if not isinstance(moves, dict):
            moves = {}
        default = moves.get('default') if isinstance(moves.get('default'), dict) else {}
        moves['default'] = {
            'minDist': _num(default.get('minDist'), 60),
            'maxDist': _num(default.get('maxDist'), 240),
            'margin': _num(default.get('margin'), 20),
            'leadSec': _num(default.get('leadSec'), 2),
            'tailSec': _num(default.get('tailSec'), 2),
        }
        actions = []
        for item in moves.get('actions') or []:
            if isinstance(item, dict) and isinstance(item.get('name'), str) and item['name']:
                params = item.get('params') if isinstance(item.get('params'), dict) else {}
                actions.append({'name': item['name'], 'params': params})
        moves['actions'] = actions
        anims['moves'] = moves

        cats = []
        for c in anims.get('categories') or []:
            if isinstance(c, dict):
                names = _str_list(c.get('actions'))
                if names:
                    cats.append({
                        'id': str(c.get('id') or '动作'),
                        'weight': _num(c.get('weight'), 0),
                        'noMirror': bool(c.get('noMirror')),
                        'actions': names,
                    })
        anims['categories'] = cats

        events_anim = anims.get('events') or {}
        anims['events'] = (
            {str(k): list(v) for k, v in events_anim.items() if isinstance(v, list)}
            if isinstance(events_anim, dict)
            else {}
        )

        sleep_sets = []
        for s in anims.get('sleep') or []:
            if isinstance(s, dict):
                entry = {
                    'start': _str_list(s.get('start')),
                    'loop': _str_list(s.get('loop')),
                    'end': _str_list(s.get('end')),
                }
                if entry['start'] and entry['loop'] and entry['end']:
                    sleep_sets.append(entry)
        if sleep_sets:
            anims['sleep'] = sleep_sets
        else:
            anims.pop('sleep', None)

    # ------------------------------------------------------------------ 素材
    def anim_path(self, name: str) -> Optional[str]:
        '''动画名 → webm 绝对路径；文件不存在返回 None（调用方跳过并告警）。'''
        if not name:
            return None
        path = os.path.join(WEBM_DIR, name + '.webm')
        return path if os.path.isfile(path) else None

    def meme_path(self, name: str) -> Optional[str]:
        '''表情包名 → png 绝对路径。'''
        path = os.path.join(MEMES_DIR, name + '.png')
        return path if os.path.isfile(path) else None

    def font_path(self) -> Optional[str]:
        '''气泡字体：优先插件内置字体，缺失返回 None（渲染层回落系统字体）。'''
        prefer = os.path.join(FONT_DIR, '上首软糖体.ttf')
        if os.path.isfile(prefer):
            return prefer
        if os.path.isdir(FONT_DIR):
            for fn in sorted(os.listdir(FONT_DIR)):
                if fn.lower().endswith(('.ttf', '.otf', '.ttc')):
                    return os.path.join(FONT_DIR, fn)
        return None

    # ------------------------------------------------------------------ 小功能
    def feature(self, key: str) -> Optional[Dict[str, str]]:
        '''取一个小功能定义；未配置返回 None。'''
        return self.feature_defs.get(key)

    def feature_trigger(self, key: str, arg: str = '') -> str:
        '''
        把小功能的触发词模板填上参数。

        @param key: feature id
        @param arg: 参数（城市名等）；模板里没有 {arg} 时忽略
        @returns: 可直接发给后端的触发词；该功能未配置时返回空串
        '''
        item = self.feature_defs.get(key)
        if not item:
            return ''
        return item['trigger'].replace('{arg}', arg or '').strip()

    # ------------------------------------------------------------------ 便捷
    @property
    def body_height(self) -> int:
        '''本体高度：与 dsh-pet 一致按 9:16 由宽度推出。'''
        return max(1, int(round(self.size * 9 / 16)))

    def has_sleep(self) -> bool:
        '''该条目是否有睡觉功能（没写 sleep 就不显示入口）。'''
        return bool(self.animations.get('sleep'))

    def pool(self, key: str) -> List[str]:
        return list(self.animations.get(key) or [])


def _str_list(value: Any) -> List[str]:
    '''非数组 → 空表；数组里只留非空字符串。'''
    if not isinstance(value, (list, tuple)):
        return []
    return [v for v in value if isinstance(v, str) and v]


def _num(value: Any, fallback: float) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    return f


def _positive_num(value: Any, fallback: float) -> float:
    '''正数就用它；非数字 / 非正数回落默认（周期不能是 0 或负数）。'''
    try:
        f = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    return f if f > 0 else float(fallback)


def load(plugin_path: str = PLUGIN_JSON, animations_path: str = ANIMATIONS_JSON) -> PetConfig:
    '''
    载入两份配置并合并默认值。

    @param plugin_path: 插件配置路径
    @param animations_path: 动画池配置路径
    @returns: 可直接使用的 PetConfig
    '''
    user = jsonc.load_file_or_none(plugin_path) or {}
    plugin = _merge(DEFAULT_PLUGIN, user if isinstance(user, dict) else {})
    assets = jsonc.load_file_or_none(animations_path) or {}
    if not assets:
        print('[dsh-pet] 警告：%s 缺失或为空，动画池将为空' % os.path.basename(animations_path))
    return PetConfig(plugin, assets)