# -*- coding: utf-8 -*-
'''
动画状态机：随机链掷骰、播完判定、睡觉三段、工作状态档位、碎碎念联动。
================================================================
逐条对应 dsh-pet 的：
  src/shared/pickers.ts            —— 随机选择（已移植到 pickers.py）
  src/client/pet/animation/cues.ts —— 播完判定
  src/client/pet/animation/next-animation.ts —— 下一段自播
  src/client/pet/card/animation-flow.ts      —— 落地执行
  src/client/pet/card/sleep-machine.ts       —— 睡觉状态机

本模块只做决策，不碰窗口、不解码、不弹气泡：需要「真的播某段动画」时
调用 `on_play(name, once)`，由 UI 层换源。
'''

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from . import pickers
from .config import PetConfig
from .pickers import is_event_anim, next_work_status_anim, pick, pick_slot, pool_includes, roll_kind

#: 工作状态档位（对应 animations.events.workStatus 索引，顺序即档位）
WORK_STATUS_STATES = ('thinking', 'working', 'result', 'waiting', 'success', 'error')
WORK_STATUS_INDEX = {
    'thinking': 0,   # 回合开始
    'working': 1,    # 工具调用
    'result': 2,     # 工具完成
    'waiting': 3,    # 等待批准
    'success': 4,    # 回合完成
    'error': 5,      # 出错 / 达上限
}

#: 终态：播完就回随机链，不再续播档位动画
_TERMINAL = ('success', 'error')


class Animator:
    '''
    一只宠物的动画状态机。

    `on_play` 由 UI 层注入：`on_play(name, once)`。
    `request_walk` 由 UI 层注入：`request_walk(name) -> bool`，返回是否真的走位
    （占用中/走不过去返回 False，状态机会退回原地随机动作）。
    '''

    def __init__(self, cfg: PetConfig) -> None:
        self.cfg = cfg
        self.on_play: Callable[[str, bool], None] = lambda name, once: None
        self.request_walk: Optional[Callable[[str], bool]] = None
        self.on_sleep_phase: Callable[[str], None] = lambda phase: None
        #: 随机链节流（由 UI 注入）：返回 True = 本轮已接管，状态机不再自己掷骰
        self.on_random_due: Optional[Callable[[], bool]] = None

        #: 当前动画名与是否单次
        self.current: str = ''
        self.once: bool = True
        #: 朝向：left = 素材原样，right = 镜像
        self.facing: str = 'left'
        #: 冻结（拖拽中）：随机链与档位恢复都不动手
        self.frozen: bool = False
        #: 工作状态（None = 空闲）
        self.work_state: Optional[str] = None
        #: 睡觉阶段：None / 'start' / 'loop' / 'end'
        self._sleep_phase: Optional[str] = None
        self._sleep_set: Optional[Dict[str, List[str]]] = None

    # ------------------------------------------------------------------ 基础
    def _play(self, name: str, once: bool) -> None:
        '''记录并请求 UI 换源。'''
        if not name:
            return
        self.current = name
        self.once = bool(once)
        self.on_play(name, self.once)

    def pool(self, key: str) -> List[str]:
        return list(self.cfg.animations.get(key) or [])

    def events(self) -> Dict[str, Any]:
        return self.cfg.animations.get('events') or {}

    def is_event(self, name: str) -> bool:
        return is_event_anim(self.events(), name)

    # ------------------------------------------------------------------ 睡觉
    def sleeping(self) -> bool:
        '''此刻是否在睡（含入睡与醒来两段过渡）。'''
        return self._sleep_phase is not None

    def sleep_phase(self) -> Optional[str]:
        '''当前睡觉阶段；醒着返回 None。'''
        return self._sleep_phase

    def has_sleep(self) -> bool:
        return bool(self.cfg.animations.get('sleep'))

    def start_sleep(self) -> bool:
        '''
        入睡：随机挑一整套，播 start 段。

        @returns: 是否成功进入睡觉（没有 sleep 配置返回 False）
        '''
        if self._sleep_phase is not None:
            return True
        sets = self.cfg.animations.get('sleep') or []
        chosen = pickers.pick_sleep_set(sets)
        if not chosen:
            return False
        self._sleep_set = chosen
        self._sleep_phase = 'start'
        self.on_sleep_phase('start')
        self._play(pick(chosen.get('start') or []), True)
        return True

    def wake(self) -> bool:
        '''醒来：播 end 段。'''
        if self._sleep_phase != 'end':
            if self._sleep_set is None:
                sets = self.cfg.animations.get('sleep') or []
                if not sets:
                    return False
                self._sleep_set = sets[0]
            self._sleep_phase = 'end'
            self.on_sleep_phase('end')
            self._play(pick(self._sleep_set.get('end') or []), True)
        return True

    def _sleep_consume_ended(self) -> bool:
        '''
        睡觉三段的推进；返回 True 表示这次 ended 已被睡觉状态机接管。

        start 播完 → loop（循环播放，不再有 ended）
        end 播完 → 睡眠结束，交回随机链
        '''
        if self._sleep_phase is None or self._sleep_set is None:
            return False
        if self._sleep_phase == 'start':
            self._sleep_phase = 'loop'
            self.on_sleep_phase('loop')
            self._play(pick(self._sleep_set.get('loop') or []), False)
            return True
        if self._sleep_phase == 'end':
            self._sleep_phase = None
            self._sleep_set = None
            self.on_sleep_phase('done')
            self._random_next()
            return True
        # loop 阶段是循环动画，正常情况下收不到 ended；真收到就一律忽略
        return True

    # ------------------------------------------------------------------ 工作状态
    def set_work_status(self, state: Optional[str]) -> None:
        '''
        应用工作状态：档位变化时切到对应动画。

        后端没有结构化事件流，这里的 state 由调用方（按自己的轮次或轮询）推断；
        档位 2/3（tool result / 等待批准）在没有事件源的实现里永远不会出现。
        '''
        if state == self.work_state:
            return
        self.work_state = state
        if state is None:
            return
        if self.sleeping() or self.frozen:
            return
        idx = WORK_STATUS_INDEX.get(state)
        if idx is None:
            return
        pool = self.events().get('workStatus') or []
        if idx >= len(pool):
            return
        slot = pool[idx]
        name = pick_slot(slot, self.current)
        if not name:
            return
        # 多候选档位 → once（播完轮换）；单候选 → 循环；终态一律 once
        once = state in _TERMINAL or (isinstance(slot, (list, tuple)) and len(slot) > 1)
        self._play(name, once)

    def resume_work_status(self) -> bool:
        '''
        非终态工作状态回到档位循环；冻结、睡觉、空闲与终态都返回 False。
        '''
        if self.frozen or self.sleeping():
            return False
        if not self.work_state or self.work_state in _TERMINAL:
            return False
        pool = self.events().get('workStatus') or []
        idx = WORK_STATUS_INDEX.get(self.work_state)
        if idx is None or idx >= len(pool):
            return False
        slot = pool[idx]
        name = pick_slot(slot, self.current)
        if not name:
            return False
        once = isinstance(slot, (list, tuple)) and len(slot) > 1
        self._play(name, once)
        return True

    # ------------------------------------------------------------------ 随机链
    def _random_next(self) -> None:
        '''
        随机链的交棒点。

        UI 层注入 `on_random_due`（随机动画节流）后由它决定要不要现在抽：
        返回 True = 已接管（切到循环待机、隔一段随机时间再抽）；
        没注入或它说不管，就自己按权重掷骰。
        '''
        if self.on_random_due is not None and self.on_random_due():
            return
        self.pick_next()

    def pick_next(self) -> None:
        '''
        按权重掷骰选择下一段自播动画。

        占用（拖拽/睡觉）时直接返回——随机动画、转向、走位一起停住。
        '''
        if self.frozen or self.sleeping():
            return
        roll = __import__('random').random()
        kind = roll_kind(roll, self.cfg.weights, fixed=self.cfg.fixed_enabled)

        if kind == 'idle':
            self._play(pick(self.pool('idle'), self.current), True)
            return
        if kind == 'turn':
            self._play(pick(self.pool('turn'), self.current), True)
            return
        if kind == 'move':
            moves = self.cfg.animations.get('moves') or {}
            names = [a['name'] for a in moves.get('actions') or []]
            if names:
                name = pick(names, self.current)
                if self.request_walk is not None and self.request_walk(name):
                    return  # 走位自己已经切了动画
            # 走不过去 / 没有移动池 → 退回原地随机动作
        action = pickers.pick_category_action(
            self.cfg.animations.get('categories') or [],
            self.pool('idle'),
            self.facing,
            self.current,
        )
        self._play(action.get('name') or '', True)

    # ------------------------------------------------------------------ 播完判定
    def handle_ended(self) -> Dict[str, Any]:
        '''
        前台播完的判定（对应 cues.ts 的 decideEndedCue + animation-flow 的落地）。

        返回一个 cue 字典供调用方记录/调试；副作用是直接推进状态并换源。
        '''
        if self.frozen:
            return {'kind': 'ignore'}
        if self._sleep_consume_ended():
            return {'kind': 'sleep'}

        animations = self.cfg.animations
        current = self.current
        is_event = is_event_anim(self.events(), current)
        active = self.work_state is not None and self.work_state not in _TERMINAL

        if is_event and active:
            nxt = next_work_status_anim(self.events().get('workStatus') or [], current)
            if nxt:
                self._play(nxt, True)
                return {'kind': 'work-rotate', 'anim': nxt}
            if pool_includes(self.events().get('workStatus') or [], current):
                self._play(current, False)
                return {'kind': 'work-replay'}

        if is_event:
            if self.resume_work_status():
                return {'kind': 'event-done-resume'}
            self._play(pick(self.pool('idle'), current), True)
            return {'kind': 'event-done'}

        if current in self.pool('turn'):
            next_facing = 'right' if self.facing == 'left' else 'left'
            self.facing = next_facing
            self._random_next()
            return {'kind': 'turn', 'facing': next_facing}

        if current in self.pool('drag') or current in self.pool('clicks') or current in self.pool('impacts'):
            if self.resume_work_status():
                return {'kind': 'interaction-done-resume'}
            self._play(pick(self.pool('idle'), current), True)
            return {'kind': 'interaction-done'}

        self._random_next()
        return {'kind': 'random'}

    # ------------------------------------------------------------------ 碎碎念
    def speak(self, anim: bool = True) -> Optional[str]:
        '''
        碎碎念：抽一段 whisper 事件动画。

        @param anim: False = 只弹气泡不换动画（睡觉时说梦话）
        @returns: 选中的动画名；未联动动画返回 None
        '''
        if not anim or self.sleeping():
            return None
        pool = self.events().get('whisper') or []
        if not pool:
            return None
        slot = pick(pool, self.current)
        name = pick_slot(slot, self.current)
        if not name:
            return None
        self._play(name, True)
        return name

    # ------------------------------------------------------------------ 显式点播
    def play_animation(self, name: str, once: bool = True) -> bool:
        '''
        显式点播（右键菜单 / 交互触发）；睡觉期间拒绝。

        @returns: 是否接受
        '''
        if self.sleeping():
            return False
        if not self.cfg.anim_path(name):
            return False
        # 文字类动画朝右镜像会颠倒：点播前强制朝左
        if pickers.is_no_mirror_animation(self.cfg.animations.get('categories') or [], name):
            self.facing = 'left'
        self._play(name, once)
        return True

    def click_response(self) -> Optional[str]:
        '''点击回应：随机抽一个 clicks 动画（睡觉时拒绝）。'''
        if self.sleeping():
            return None
        name = pick(self.pool('clicks'), self.current)
        if name and self.cfg.anim_path(name):
            self._play(name, True)
            return name
        return None

    def impact_response(self) -> Optional[str]:
        '''撞击回应：随机抽一个 impacts 动画（睡着时不播，避免把睡姿换掉）。'''
        if self.sleeping() or not self.cfg.impact_anim_enabled:
            return None
        pool = self.pool('impacts')
        if not pool:
            return None
        name = pick(pool, self.current)
        if name and self.cfg.anim_path(name):
            self._play(name, True)
            return name
        return None