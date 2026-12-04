# -*- coding: utf-8 -*-
'''
随机选择逻辑：与 dsh-pet 的 src/shared/pickers.ts 同构。
================================================================
随机链必须走这里，保证与上游同一套权重语义（含 fixedEnabled 把
turn/move 权重按 0 算、noMirror 分类朝右时跳过）。

纯函数、无副作用、不依赖 GUI。
'''

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Optional, Sequence


def pick(pool: Sequence[Any], exclude: Any = None) -> Any:
    '''
    从池里等概率抽一个；exclude 避开某个名字（减少连续重复）。

    排除后池空（单元素池 + 排除自己）退回原池抽，宁可重复也不返回 None。
    '''
    if not pool:
        return None
    entries = [n for n in pool if n != exclude] if exclude is not None else list(pool)
    src = entries if entries else list(pool)
    return src[random.randrange(len(src))]


def pick_sleep_set(sets: Sequence[Any]) -> Any:
    '''
    挑一套睡觉动作：整套随机，保证 start / loop / end 来自同一套，
    否则会出现「蹲着入睡、趴着醒来」。
    '''
    if not sets:
        return None
    return sets[random.randrange(len(sets))]


def slot_names(slot: Any) -> List[str]:
    '''档位槽位 → 名字列表（字符串槽位 = 单元素；数组槽位 = 成员）。'''
    if isinstance(slot, str):
        return [slot] if slot else []
    if isinstance(slot, (list, tuple)):
        return [s for s in slot if isinstance(s, str) and s]
    return []


def pick_slot(slot: Any, exclude: Optional[str] = None) -> Optional[str]:
    '''
    事件档位取值：字符串槽位原样返回；数组槽位 = 档内候选，随机抽 1 并尽量避开 exclude。
    '''
    if isinstance(slot, str):
        return slot or None
    names = slot_names(slot)
    if not names:
        return None
    return pick(names, exclude)


def slot_includes(slot: Any, anim: str) -> bool:
    '''槽位是否包含某动画名（字符串按名比，数组查成员）。'''
    if isinstance(slot, str):
        return slot == anim
    return anim in slot_names(slot)


def pool_includes(pool: Sequence[Any], anim: str) -> bool:
    '''事件池（档位槽位数组）是否包含某动画名。'''
    return any(slot_includes(slot, anim) for slot in pool or [])


def is_event_anim(events: Optional[Dict[str, Any]], anim: str) -> bool:
    '''整个 events 段是否包含某动画名。'''
    if not events:
        return False
    return any(pool_includes(pool, anim) for pool in events.values())


def next_work_status_anim(pool: Sequence[Any], current: str) -> Optional[str]:
    '''
    工作状态播完后的续播决策：多候选档位返回档内下一候选，让长时间状态自动轮换；
    单候选档位或动画不属于该池返回 None。
    '''
    for slot in pool or []:
        if slot_includes(slot, current):
            if isinstance(slot, (list, tuple)) and len(slot) > 1:
                return pick_slot(slot, current)
            return None
    return None


def random_between(lo: float, hi: float) -> int:
    '''[lo, hi) 区间内的随机整数。'''
    return int(math.floor(lo + random.random() * (hi - lo)))


def pick_weighted_category(categories: Sequence[Dict[str, Any]], facing: str) -> Optional[Dict[str, Any]]:
    '''
    按权重在分类池中选一个分类；镜像（朝右）时排除 noMirror 分类并归一化剩余权重。
    '''
    cats = [c for c in (categories or []) if c.get('actions')]
    if not cats:
        return None
    filtered = [c for c in cats if not (c.get('noMirror') and facing == 'right')]
    eligible = filtered if filtered else cats
    total_w = sum(float(c.get('weight', 0)) for c in eligible) or 1.0
    t = random.random() * total_w
    for c in eligible:
        t -= float(c.get('weight', 0))
        if t <= 0:
            return c
    return eligible[-1]


def roll_kind(roll: float, weights: Dict[str, Any], fixed: bool = False) -> str:
    '''
    按权重掷骰：roll ∈ [0,1) → 下一个动画类别。

    (idle + turn + move) / 100 是这三档的占比和，剩余概率归入 action。
    fixed 为真时 turn / move 权重按 0 算（宠物固定，不自己转向/走开）。
    '''
    idle = float(weights.get('idle', 0) or 0)
    turn = 0.0 if fixed else float(weights.get('turn', 0) or 0)
    move = 0.0 if fixed else float(weights.get('move', 0) or 0)
    if roll < idle / 100.0:
        return 'idle'
    if roll < (idle + turn) / 100.0:
        return 'turn'
    if roll < (idle + turn + move) / 100.0:
        return 'move'
    return 'action'


def pick_category_action(
    categories: Sequence[Dict[str, Any]],
    idle_pool: Sequence[str],
    facing: str,
    current: str,
) -> Dict[str, str]:
    '''从分类池选一个动作；无可用分类时回退 idle 池。'''
    cat = pick_weighted_category(categories, facing)
    if not cat:
        return {'id': 'FALLBACK', 'name': pick(idle_pool, current) or ''}
    return {'id': str(cat.get('id', '')), 'name': pick(cat.get('actions') or [], current) or ''}


def is_no_mirror_animation(categories: Sequence[Dict[str, Any]], anim: str) -> bool:
    '''该动画是否属于 noMirror 分类（文字类）：朝右镜像时点播前强制朝左，避免文字镜像。'''
    return any(c.get('noMirror') is True and anim in (c.get('actions') or []) for c in categories or [])