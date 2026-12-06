# -*- coding: utf-8 -*-
'''
宠物主窗口：把解码、物理、状态机、气泡、菜单、提示词装到一起。
================================================================
这是插件的「心脏」，等价于 dsh-pet 里 src/client/pet/card/* 那一片的协作：

  Playback      换源与取帧   ← animation.ts / media.ts
  Animator      决策该播什么 ← cues.ts / animation-flow.ts / sleep-machine.ts
  ThrowState    拖拽抛掷物理 ← physics/*.ts
  LayeredWindow 逐像素透明窗 ← Electron 透明窗 + <video>
  Bubble        气泡浮层     ← bubble.ts
  PromptKit     统一提示词   ← 本次改造新增
  QuickAsker    触发词问答   ← 本次改造新增

全部由同一个 Tk `after(16)` 心跳驱动（约 60fps）：
  pump 消息 → 物理 → 取帧 → 合成 → 贴窗

**提示词架构（本次改造的核心）**
  人设与「碎碎念 / 说梦话 / 天气 / 黄历」的做法规程，全部写在插件根目录的
  `prompt.md` 里，由 PromptKit 一次性组装。之后这些功能只往后端发**一句触发词**
  （`（碎碎念）`、`（天气 北京）`），不再每次现灌长指令。

  但这套规程要靠 `#bot prompt PROMPTOVERWRITE` 才装得进后端，而
  **该指令会把当前会话清空重置**（等于截断用户正在进行的对话）。
  所以 `prompt.overwriteEnabled` 默认 false：

    * 关：启动时不装提示词；碎碎念直接用本地台词兜底（不往会话发无意义标记），
          小功能菜单提示「需要先开启提示词覆写」；
    * 开：启动时在后台装一次，装成功后才启用触发词路径；
          也可随时用右键菜单「重载提示词」手动装。

交互（分层窗口按 alpha 命中测试，透明处自动穿透）：
  * 左键点一下   → 点击回应动画 + 音效（睡着则弹拒绝台词）
  * 左键按住拖   → 弹簧跟手 + 拖拽动画；松手按轨迹甩出（含 Q 弹落地）
  * 右键         → 菜单（动作 / 配图 / 小功能 / 碎碎念 / 对话 / 睡觉 / 提示词 / 重载 / 退出）
'''

from __future__ import annotations

import math
import os
import random
import sys
import threading
import time
import tkinter as tk
from tkinter import simpledialog
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from . import menu as menu_mod
from . import pickers
from .animator import Animator
from .bubble import Bubble, register_font
from .client import BackendClient
from .config import PetConfig
from .physics import (
    MAX_STEP_DT,
    Physics,
    ThrowState,
    estimate_release_velocity,
    landing_squash,
    spring_step,
    trim_trail,
)
from .marks import split_marks
from .playback import Playback
from .promptkit import PromptKit
from .quickask import QuickAsker
from .workstatus import WorkStatusProbe
from .sprite import clamp_tilt, compose, squash_progress, travel_angle
from .whisper import FALLBACK_LINES, pick_meme
from .win_layer import LayeredWindow, work_area

IS_WIN = sys.platform.startswith('win')

#: 拖拽判定阈值（px）：小于它算点击，不算拖
DRAG_THRESHOLD = 5

#: 心跳间隔（ms）：约 60fps
TICK_MS = 16

#: 落地 Q 弹总时长（ms）
SQUASH_MS = 220

#: 撞击速度超过它就值得播撞击动画（px/s）
IMPACT_ANIM_SPEED = 700.0

#: 走位基准速度（px/s，按 462 基准宽），实际按 size 等比
WALK_SPEED_REF = 90.0

#: 素材基准宽（与 dsh-pet 的 PET_REF_WIDTH 一致）：移动距离按 size/462 缩放
PET_REF_WIDTH = 462.0


class PetWindow:
    '''
    一只桌宠。

    生命周期：构造（建分层窗）→ start()（起心跳）→ destroy()。
    '''

    def __init__(self, root: tk.Tk, cfg: PetConfig, client: BackendClient) -> None:
        self.root = root
        self.cfg = cfg
        self.client = client

        # —— 窗口尺寸与初始位置：先算坐标，再建窗（_init_position 里要调 win.move）
        self.size = int(cfg.size)
        self.body_h = int(cfg.body_height)
        self.x, self.y = self._corner_position()

        self.win = LayeredWindow(
            self.size,
            self.body_h,
            title='dsh-pet-' + cfg.name,
            topmost=cfg.topmost,
            on_mouse=self._on_mouse,
        )
        self.win.move(int(self.x), int(self.y))

        # —— 子系统
        self.playback = Playback(cfg)
        self.animator = Animator(cfg)
        self.animator.on_play = self._on_play
        self.animator.request_walk = self._request_walk
        # 随机链节流：播完随机动作先进循环待机，隔随机时间再抽下一段
        self.animator.on_random_due = self._on_random_due
        self.phys = Physics(
            gravity=cfg.gravity,
            restitution=cfg.restitution,
            ground_friction=cfg.ground_friction,
            ceiling_bounce=cfg.ceiling_bounce,
            throw_power=cfg.throw_power,
        )

        # —— 提示词与问答（触发词链路）
        self.prompt_kit = PromptKit(cfg)
        # 通道 A：问答每轮轮询时把 state 喂给工作状态（不用另开轮询，避免抢文本）
        self.asker = QuickAsker(client, on_state=self._on_ask_state)
        #: 统一提示词是否真的装进了后端。只有它为真，触发词才有意义。
        self._prompt_applied = False
        #: 工作状态探针（start() 里按配置创建）
        self.work_probe: Optional[WorkStatusProbe] = None

        # —— 字体与气泡
        self._font_family = register_font(cfg.font_path() or '') or 'Microsoft YaHei UI'
        self.bubble = Bubble(root, font_family=self._font_family, font_size=13, max_width=320)

        # —— 运动状态
        self._mode = 'idle'                                   # idle / drag / fly
        self._throw: Optional[ThrowState] = None
        self._drag_active = False
        self._drag_moved = False
        self._drag_grab: Tuple[float, float] = (0.0, 0.0)     # 按下时指针相对窗口的偏移
        self._drag_target: Tuple[float, float] = (0.0, 0.0)
        self._drag_vel: Tuple[float, float] = (0.0, 0.0)
        self._trail: List[Dict[str, float]] = []

        # —— 姿态
        self._tilt = 0.0
        self._squash_t0 = 0.0
        self._squash_amp = 1.0
        self._last_impact = 0.0
        self._pending_impact_anim = False

        # —— 走位
        self._walk: Optional[Dict[str, float]] = None

        # —— 随机链节流：待机到点的时间戳与当前待机动画（0 / 空 = 没在等）
        self._random_hold_until = 0.0
        self._hold_anim = ''

        # —— 计时器与生命周期
        self._last_tick = time.time()
        self._tick_job: Optional[str] = None
        self._whisper_job: Optional[str] = None
        self._sleep_talk_job: Optional[str] = None
        self._destroyed = False

        # —— 菜单
        self._menu: Optional[tk.Menu] = None

    # ================================================================== 位置
    def _corner_position(self) -> Tuple[float, float]:
        '''
        按配置的角落 + 边距算出初始位置（工作区内，已扣掉任务栏）。

        抽成「纯计算」而不是直接改 self.x：构造期还没有 win 可以 move。
        '''
        ax, ay, aw, ah = work_area()
        mx, my = int(self.cfg.margin_x), int(self.cfg.margin_y)
        corner = self.cfg.corner
        if corner == 'top-left':
            x, y = ax + mx, ay + my
        elif corner == 'bottom-left':
            x, y = ax + mx, ay + ah - self.body_h - my
        elif corner == 'bottom-right':
            x, y = ax + aw - self.size - mx, ay + ah - self.body_h - my
        else:  # top-right（默认）
            x, y = ax + aw - self.size - mx, ay + my
        # 夹进工作区：屏幕比宠物还小时不至于跑到屏幕外
        x = max(ax, min(x, ax + aw - self.size))
        y = max(ay, min(y, ay + ah - self.body_h))
        return float(x), float(y)

    def _init_position(self) -> None:
        '''回到配置的初始角落（会真的移动窗口）。'''
        self.x, self.y = self._corner_position()
        self.win.move(int(self.x), int(self.y))

    def _bounds(self) -> Tuple[float, float, float, float]:
        '''抛掷边界：身体贴屏幕边缘才反弹。'''
        ax, ay, aw, ah = work_area()
        return (
            float(ax),
            float(ay),
            float(ax + aw - self.size),
            float(ay + ah - self.body_h),
        )

    def _anchor(self) -> Tuple[int, int, int, int]:
        '''气泡锚点：当前窗口的 (x, y, w, h)。'''
        return (int(self.x), int(self.y), self.size, self.body_h)

    # ================================================================== 心跳
    def start(self) -> None:
        '''起心跳、播第一段待机、按配置决定是否装提示词。'''
        idle = pickers.pick(self.cfg.pool('idle'))
        if idle:
            # 先记名再换源：播完判定靠 animator.current 认「刚播完的是哪一段」
            self.animator.current = idle
            self.animator.once = True
            self._on_play_direct(idle, True)
        self._last_tick = time.time()
        self._schedule_tick()
        self._schedule_whisper()
        # 工作状态联动：双通道（自己的 state + 侧听后端工况），详见 workstatus.py
        if self.cfg.work_status_enabled:
            interval = float((self.cfg.plugin.get('backend') or {}).get('statePollSec') or 2.0)
            self.work_probe = WorkStatusProbe(self.client, interval=interval)
            self.work_probe.start()
        # 提示词覆写默认关（会截断会话）；开了才在后台装一次
        if self.cfg.prompt_overwrite_enabled:
            self.apply_prompt(announce=True)

    def _schedule_tick(self) -> None:
        if self._destroyed:
            return
        self._tick_job = self.root.after(TICK_MS, self._tick)

    def _tick(self) -> None:
        '''
        一个心跳：消息 → 物理 → 取帧 → 合成 → 贴窗。

        任何一帧内部异常都不允许让循环停掉（停在半路的表现是「宠物僵在那里、
        点不动也拖不动」），所以整段包在 try/finally 里，finally 里继续调度。
        '''
        if self._destroyed:
            return
        try:
            # 1) 必须抽消息：不抽就收不到鼠标事件（点/拖/右键全部失效）
            if not self.win.pump():
                self._destroyed = True
                return

            # 工作状态：把探针攒下的档位变化应用掉（探针在后台线程探测）
            if self.work_probe is not None:
                state = self.work_probe.poll()
                if state is not None:
                    self.animator.set_work_status(state if state != 'expired' else None)

            now = time.time()
            dt = min(max(now - self._last_tick, 0.0), MAX_STEP_DT)
            self._last_tick = now

            # 2) 物理与姿态
            self._step_physics(dt)
            self._step_walk(now)
            self._step_tilt(dt)
            self._step_random_hold(now)

            # 3) 取帧（可能触发播完）
            got, ended = self.playback.poll()
            if ended:
                self._handle_ended()

            # 4) 合成并贴窗：只有新帧才整幅上传，否则只挪窗口（省带宽）
            if got:
                img = self._compose_frame(now)
                if img is not None:
                    self.win.set_image(img, int(self.x), int(self.y))
            else:
                self.win.move(int(self.x), int(self.y))
        except Exception as e:  # noqa: BLE001 - 单帧异常不该中断心跳
            print('[dsh-pet] 心跳异常: %s' % e)
        finally:
            self._schedule_tick()

    # ================================================================== 物理
    def _step_physics(self, dt: float) -> None:
        '''拖拽跟手或抛掷积分。'''
        if self._mode == 'drag':
            target_x, target_y = self._drag_target
            if self.cfg.drag_spring:
                vx, vy = self._drag_vel
                vx = spring_step(vx, self.x, target_x, dt, self.cfg.throw_power)
                vy = spring_step(vy, self.y, target_y, dt, self.cfg.throw_power)
                self._drag_vel = (vx, vy)
                self.x += vx * dt
                self.y += vy * dt
            else:
                # 刚性跟随：每帧直接把盒子贴到指针目标
                self.x, self.y = target_x, target_y
            bx0, by0, bx1, by1 = self._bounds()
            self.x = min(max(self.x, bx0), bx1)
            self.y = min(max(self.y, by0), by1)
            return

        if self._mode != 'fly' or self._throw is None:
            return

        st = self._throw
        res = st.step(dt, self._bounds(), self.phys)
        hit = res.get('hit')
        if hit is not None:
            self._last_impact = float(hit[1])
            if self.cfg.impact_anim_enabled and self._last_impact > IMPACT_ANIM_SPEED:
                self._pending_impact_anim = True
        if res.get('bounced'):
            self._start_squash(landing_squash(self._last_impact))
        self.x, self.y = st.x, st.y

        if res.get('atRest') or st.resting():
            self._land()

    def _start_squash(self, amp: float) -> None:
        '''开一次 Q 弹（amp < 1 = 压扁，0.55~0.9 之间）。'''
        self._squash_amp = min(1.0, max(0.2, float(amp)))
        self._squash_t0 = time.time()

    def _land(self) -> None:
        '''落地收尾：回位、按撞击强度决定播撞击动画还是回随机链。'''
        self._mode = 'idle'
        self._throw = None
        impact = self._last_impact
        self._last_impact = 0.0
        self._start_squash(landing_squash(impact))
        if self._pending_impact_anim:
            self._pending_impact_anim = False
            if self.animator.impact_response():
                return
        self._random_next()

    # ================================================================== 走位
    def _request_walk(self, name: str) -> bool:
        '''
        尝试走位：规划一段横向移动。

        @returns: True = 已发车（动画由本方法切换）；False = 占用中 / 走不过去
        '''
        if self._walk is not None or self._mode != 'idle' or self.animator.sleeping():
            return False
        moves = self.cfg.animations.get('moves') or {}
        params: Dict[str, Any] = dict(moves.get('default') or {})
        for act in moves.get('actions') or []:
            if act.get('name') == name:
                params.update(act.get('params') or {})
                break

        scale = self.size / PET_REF_WIDTH
        min_dist = float(params.get('minDist', 60)) * scale
        max_dist = float(params.get('maxDist', 240)) * scale
        margin = float(params.get('margin', 20))
        lead = float(params.get('leadSec', 2))
        tail = float(params.get('tailSec', 2))

        direction = -1 if self.animator.facing == 'right' else 1
        dist = pickers.random_between(min_dist, max_dist)
        bx0, _by0, bx1, _by1 = self._bounds()
        target = self.x + direction * dist
        if target < bx0 + margin or target > bx1 - margin:
            return False

        speed = max(40.0, WALK_SPEED_REF * scale)
        move_sec = abs(target - self.x) / speed
        if not self.playback.play(name, once=True):
            return False
        self.animator.current = name
        self.animator.once = True
        self.animator.facing = 'left' if direction > 0 else 'right'
        self._walk = {
            'x0': self.x,
            'x1': target,
            't0': time.time() + lead,
            'dur': max(0.15, move_sec),
            'tail': tail,
        }
        return True

    def _step_walk(self, now: float) -> None:
        '''推进走位（纯位置插值，动画由 Playback 自己播）。'''
        w = self._walk
        if w is None:
            return
        t0, dur = w['t0'], w['dur']
        if now < t0:
            return
        u = min(1.0, (now - t0) / dur)
        # easeInOutSine：起停都不生硬
        e = 0.5 - 0.5 * math.cos(math.pi * u)
        self.x = w['x0'] + (w['x1'] - w['x0']) * e
        if u >= 1.0 and now >= t0 + dur + w['tail']:
            self._walk = None

    # ================================================================== 倾斜
    def _step_tilt(self, dt: float) -> None:
        '''飞行中随速度轻微倾斜，落地后缓动回正。'''
        target = 0.0
        if self.cfg.flight_tilt and self._mode == 'fly' and self._throw is not None:
            vx, vy = self._throw.vx, self._throw.vy
            if math.hypot(vx, vy) > 60:
                target = clamp_tilt(travel_angle(vx, vy) * 0.25)
        # 一阶缓动，18Hz 的响应与上游一致
        k = min(1.0, dt * 18.0)
        self._tilt += (target - self._tilt) * k
        if abs(self._tilt) < 0.2:
            self._tilt = 0.0

    # ================================================================== 合成
    def _compose_frame(self, now: float) -> Optional[Image.Image]:
        '''取当前帧 + 镜像 / 倾斜 / 挤压。'''
        src = self.playback.image
        if src is None:
            return None
        squash = 1.0
        if self._squash_t0 > 0:
            elapsed = (now - self._squash_t0) * 1000.0
            sy = squash_progress(elapsed, SQUASH_MS, self._squash_amp)
            if sy is None:
                self._squash_t0 = 0.0
            else:
                squash = sy
        return compose(src, facing=self.animator.facing, tilt_deg=self._tilt, squash=squash)

    # ================================================================== 动画回调
    def _on_play(self, name: str, once: bool) -> None:
        '''状态机要求换源。'''
        self._on_play_direct(name, once)

    def _on_play_direct(self, name: str, once: bool) -> None:
        '''真正换源；失败时退回待机，避免链断死。'''
        if not name:
            return
        if self.playback.play(name, once):
            return
        idle = pickers.pick(self.cfg.pool('idle'))
        if idle and idle != name and self.playback.play(idle, once=True):
            self.animator.current = idle
            return
        # 连待机都没有：稍后重试随机链，避免整只宠物卡死
        self.root.after(200, self.animator.pick_next)

    def _handle_ended(self) -> None:
        '''播完 → 清走位 → 交给状态机决定下一步。'''
        self._walk = None
        self.animator.handle_ended()

    # ================================================================== 随机链节流
    def _on_random_due(self) -> bool:
        '''状态机把随机链交回来的闸门：能进循环待机就接管。'''
        return self._begin_idle_hold()

    def _random_next(self) -> None:
        '''落地 / 回家等入口回随机链：节流开着就先待机，到点再抽下一段。'''
        if not self._begin_idle_hold():
            self.animator.pick_next()

    def _begin_idle_hold(self) -> bool:
        '''
        切到循环待机，并随机安排下一次随机动画的时间。

        @returns: True = 已接管（调用方不要再 pick_next）；False = 现在不适合待机
        '''
        if not self.cfg.random_anim_enabled:
            return False
        if self._mode != 'idle' or self._drag_active:
            return False
        if self.animator.sleeping() or self.animator.frozen:
            return False
        if self.animator.work_state not in (None, 'success', 'error'):
            return False  # 忙碌中：让工作状态动画自己轮转
        idle = pickers.pick(self.cfg.pool('idle'))
        if not idle:
            return False
        self._walk = None
        # 先记名再换源：播完判定靠 animator.current 认「刚播完的是哪一段」
        self.animator.current = idle
        self.animator.once = False
        self._on_play_direct(idle, False)
        self._hold_anim = idle
        self._random_hold_until = time.time() + random.uniform(
            self.cfg.random_hold_min, self.cfg.random_hold_max
        )
        return True

    def _step_random_hold(self, now: float) -> None:
        '''待机节流到点：按权重抽下一段随机动画（待机 / 转向 / 移动 / 小动作）。'''
        if self._random_hold_until <= 0 or now < self._random_hold_until:
            return
        if self._mode != 'idle' or self._drag_active or self._walk is not None:
            return
        if self.animator.sleeping() or self.animator.frozen:
            return
        if self.animator.work_state not in (None, 'success', 'error'):
            return
        # 待机被别的东西顶掉（点击 / 碎碎念 / 档位动画）就作废，等它播完再重新排
        if self.animator.current != self._hold_anim:
            self._random_hold_until = 0.0
            return
        self._random_hold_until = 0.0
        self.animator.pick_next()

    # ================================================================== 鼠标
    def _on_mouse(self, event: str, sx: int, sy: int) -> None:
        '''窗口消息回调（UI 线程）。sx/sy 是屏幕像素坐标。'''
        if event == 'down':
            self._on_down(sx, sy)
        elif event == 'move':
            self._on_move(sx, sy)
        elif event == 'up':
            self._on_up(sx, sy)
        elif event == 'right':
            self._show_menu(sx, sy)

    def _on_down(self, sx: int, sy: int) -> None:
        '''按下：记录抓取偏移并捕获鼠标（拖出窗口也要能收到 up）。'''
        if not self.cfg.drag_enabled:
            return
        self._drag_active = True
        self._drag_moved = False
        self._drag_grab = (sx - self.x, sy - self.y)
        self._drag_target = (self.x, self.y)
        self._drag_vel = (0.0, 0.0)
        self._trail = [{'t': time.time() * 1000.0, 'x': float(sx), 'y': float(sy)}]
        try:
            import win32gui

            win32gui.SetCapture(self.win.hwnd)
        except Exception:  # noqa: BLE001
            pass

    def _on_move(self, sx: int, sy: int) -> None:
        '''移动：超过阈值才算拖拽，更新目标并记录轨迹。'''
        if not self._drag_active:
            return
        gx, gy = self._drag_grab
        tx, ty = sx - gx, sy - gy
        if not self._drag_moved:
            if math.hypot(tx - self.x, ty - self.y) < DRAG_THRESHOLD:
                return
            self._drag_moved = True
            self._mode = 'drag'
            self._walk = None
            self.animator.frozen = True
            drag_name = pickers.pick(self.cfg.pool('drag'))
            if drag_name:
                self._on_play_direct(drag_name, False)
        self._drag_target = (float(tx), float(ty))
        now_ms = time.time() * 1000.0
        self._trail.append({'t': now_ms, 'x': float(sx), 'y': float(sy)})
        self._trail = trim_trail(self._trail, now_ms)

    def _on_up(self, sx: int, sy: int) -> None:
        '''松开：拖过就甩出，没拖过算点击。'''
        try:
            import win32gui

            win32gui.ReleaseCapture()
        except Exception:  # noqa: BLE001
            pass
        was_drag = self._drag_moved
        self._drag_active = False
        self._drag_moved = False
        self.animator.frozen = False

        if not was_drag:
            self._on_click()
            return

        now_ms = time.time() * 1000.0
        vel = estimate_release_velocity(self._trail, now_ms, self.phys)
        self._trail = []
        self._mode = 'idle'
        self._throw = None
        if vel is None:
            # 温柔放下：夹回边界后回随机链
            bx0, by0, bx1, by1 = self._bounds()
            self.x = min(max(self.x, bx0), bx1)
            self.y = min(max(self.y, by0), by1)
            self._start_squash(0.9)
            self._random_next()
            return
        self._mode = 'fly'
        self._throw = ThrowState(self.x, self.y, vel[0], vel[1])
        self._last_impact = 0.0

    def _on_click(self) -> None:
        '''点一下：睡着说拒绝台词，否则播点击回应 + 音效。'''
        if self.animator.sleeping():
            self._say_refuse()
            return
        self._play_click_sound()
        # 点击回应优先于工作状态：播完 interaction-done 会自动恢复档位动画。
        # 反过来（先 resume_work_status）会让忙碌时点一下毫无反馈。
        if self.animator.click_response() is None:
            # 没有 clicks 池：退回档位动画，至少给一点身体反馈
            if self.cfg.work_status_enabled and self.animator.resume_work_status():
                return
            self._start_squash(0.9)

    def _say_refuse(self) -> None:
        '''睡着时被打扰：弹一句拒绝台词。'''
        line = random.choice(self.cfg.sleep_refuse_texts)
        self.bubble.show(line, anchor=self._anchor(), duration=3.0)

    def _play_click_sound(self) -> None:
        '''点击音效（内置 click-duck.wav，异步播放、不阻塞）。'''
        if not self.cfg.click_sound_enabled or not IS_WIN:
            return
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(base, 'assets', 'sound', 'click-duck.wav')
        if not os.path.isfile(path):
            return
        try:
            import winsound

            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== 菜单
    def _show_menu(self, sx: int, sy: int) -> None:
        '''右键菜单：动作 / 配图 / 小功能 / 交互项 / 提示词。'''
        if self._menu is not None:
            try:
                self._menu.destroy()
            except Exception:  # noqa: BLE001
                pass
        m = tk.Menu(self.root, tearoff=0)

        groups = menu_mod.build_tree(self.cfg.animations)
        if groups:
            anim_menu = tk.Menu(m, tearoff=0)
            for group in groups:
                sub = tk.Menu(anim_menu, tearoff=0)
                for name in group.names:
                    sub.add_command(label=name, command=lambda n=name: self._play_named(n))
                anim_menu.add_cascade(label=group.label, menu=sub)
            m.add_cascade(label='动作', menu=anim_menu)
        else:
            m.add_command(label='动作（无可用动画）', state='disabled')

        if self.cfg.memes:
            meme_menu = tk.Menu(m, tearoff=0)
            for name in self.cfg.memes:
                meme_menu.add_command(label=name, command=lambda n=name: self._show_meme(n))
            m.add_cascade(label='配图', menu=meme_menu)
        else:
            m.add_command(label='配图（无）', state='disabled')

        # 小功能：预先加载了用法，模型按提示词里的规程挑做法并处理返回
        if self.cfg.feature_defs:
            feat_menu = tk.Menu(m, tearoff=0)
            for key, item in self.cfg.feature_defs.items():
                label = item.get('label') or key
                if '{arg}' in (item.get('trigger') or ''):
                    feat_menu.add_command(
                        label=label + '…',
                        command=lambda k=key: self._run_feature_with_arg(k),
                    )
                else:
                    feat_menu.add_command(
                        label=label,
                        command=lambda k=key: self._run_feature(k, ''),
                    )
            m.add_cascade(label='小功能', menu=feat_menu)

        m.add_separator()
        m.add_command(label='碎碎念', command=self._do_whisper)
        m.add_command(label='对话', command=self._open_chat)
        if self.cfg.has_sleep():
            m.add_command(label=('起来' if self.animator.sleeping() else '睡觉'), command=self._toggle_sleep)
        m.add_separator()
        # 提示词：默认关（会截断会话），所以这里给一个显式入口
        prompt_label = '重载提示词' if self._prompt_applied else '装入提示词（会重置会话）'
        m.add_command(label=prompt_label, command=lambda: self.apply_prompt(announce=True))
        m.add_command(label='回到初始位置', command=self._go_home)
        m.add_command(label='重载配置', command=self._reload_config)
        m.add_command(label='退出桌宠', command=self._quit)
        self._menu = m
        try:
            m.tk_popup(sx, sy)
        finally:
            try:
                m.grab_release()
            except Exception:  # noqa: BLE001
                pass

    def _play_named(self, name: str) -> None:
        '''菜单点播：睡着时弹拒绝台词；素材缺失时如实告知。'''
        if self.animator.sleeping():
            self._say_refuse()
            return
        if not self.animator.play_animation(name, once=True):
            self.bubble.show('没有这段动画的素材：' + name, anchor=self._anchor(), duration=3.0)

    def _show_meme(self, name: str) -> None:
        '''菜单点播表情包：弹气泡带图。'''
        path = self.cfg.meme_path(name)
        if not path:
            self.bubble.show('缺少这张表情包：' + name, anchor=self._anchor(), duration=3.0)
            return
        self.bubble.show(
            self.cfg.memes.get(name) or name,
            image_path=path,
            anchor=self._anchor(),
            duration=6.0,
        )

    def _go_home(self) -> None:
        '''回到配置的初始角落。'''
        self._mode = 'idle'
        self._throw = None
        self._walk = None
        self._init_position()
        self._random_next()

    def _reload_config(self) -> None:
        '''重载配置（动画池 / 物理 / 提示词 / 气泡参数）；尺寸变化会重建窗口。'''
        from .config import load as load_config

        new_cfg = load_config()
        self.cfg = new_cfg
        self.playback.cfg = new_cfg
        self.animator.cfg = new_cfg
        self.prompt_kit = PromptKit(new_cfg)
        self.phys = Physics(
            gravity=new_cfg.gravity,
            restitution=new_cfg.restitution,
            ground_friction=new_cfg.ground_friction,
            ceiling_bounce=new_cfg.ceiling_bounce,
            throw_power=new_cfg.throw_power,
        )
        if int(new_cfg.size) != self.size or int(new_cfg.body_height) != self.body_h:
            self.size = int(new_cfg.size)
            self.body_h = int(new_cfg.body_height)
            self.playback.reload_size()
            self._rebuild_window()
        self._schedule_whisper()
        self.bubble.show('配置已重载', anchor=self._anchor(), duration=2.0)

    def _rebuild_window(self) -> None:
        '''尺寸变了：销毁旧分层窗，按新尺寸重建并回到原位。'''
        try:
            self.win.destroy()
        except Exception:  # noqa: BLE001
            pass
        self.win = LayeredWindow(
            self.size,
            self.body_h,
            title='dsh-pet-' + self.cfg.name,
            topmost=self.cfg.topmost,
            on_mouse=self._on_mouse,
        )
        self._init_position()

    def _toggle_sleep(self) -> None:
        '''睡觉 / 起来。'''
        if self.animator.sleeping():
            if not self.animator.wake():
                return
            line = pickers.pick(self.cfg.sleep_end_texts)
            if line:
                self.bubble.show(line, anchor=self._anchor(), duration=3.0)
            self._schedule_sleep_talk(False)
            return
        if not self.animator.start_sleep():
            return
        line = pickers.pick(self.cfg.sleep_start_texts)
        if line:
            self.bubble.show(line, anchor=self._anchor(), duration=3.0)
        self._schedule_sleep_talk(True)

    # ================================================================== 提示词
    def apply_prompt(self, announce: bool = False) -> None:
        '''
        把统一提示词装进后端会话。

        **会重置当前会话**（后端 set_prompt 清空 messages），所以只在用户显式
        开启 `prompt.overwriteEnabled` 或点菜单时调用；成功后触发词路径才启用。

        @param announce: 是否用气泡报告结果
        '''
        if not self.client.online and not self.client.ping():
            if announce:
                self.bubble.show('后端未连接，装不了提示词', anchor=self._anchor(), duration=3.0)
            return

        body = self.prompt_kit.text()

        def worker() -> None:
            ok = self.prompt_kit.apply(self.client)
            self._prompt_applied = bool(ok)

            def report() -> None:
                if self._destroyed:
                    return
                if ok:
                    self.bubble.show(
                        '提示词已装入（碎碎念 / 小功能已启用）',
                        anchor=self._anchor(),
                        duration=3.0,
                    )
                elif announce:
                    self.bubble.show('提示词装入失败', anchor=self._anchor(), duration=3.0)

            try:
                self.root.after(0, report)
            except Exception:  # noqa: BLE001
                pass

        if announce:
            print('[dsh-pet] 正在装入提示词（%d 字）…' % len(body))
        threading.Thread(target=worker, name='dsh-pet-prompt', daemon=True).start()

    def prompt_applied(self) -> bool:
        '''统一提示词是否已装进后端（触发词路径的前提）。'''
        return self._prompt_applied

    # ================================================================== 碎碎念
    def _schedule_whisper(self) -> None:
        '''按周期挂碎碎念（关闭时清掉旧任务）。'''
        if self._whisper_job is not None:
            try:
                self.root.after_cancel(self._whisper_job)
            except Exception:  # noqa: BLE001
                pass
            self._whisper_job = None
        if not self.cfg.whisper_enabled or self._destroyed:
            return
        delay_ms = int(max(10.0, self.cfg.whisper_sec) * 1000)
        self._whisper_job = self.root.after(delay_ms, self._whisper_tick)

    def _whisper_tick(self) -> None:
        self._whisper_job = None
        if self._destroyed:
            return
        self._do_whisper()
        self._schedule_whisper()

    def _do_whisper(self) -> None:
        '''
        碎碎念：只发一句触发词 `（碎碎念）`，怎么做由统一提示词规定。

        提示词没装（默认情况）时**不往会话里发无意义的标记**，
        直接用本地台词兜底——避免污染用户正在进行的对话。
        '''
        if self.animator.sleeping():
            self._say_refuse()
            return
        if not self._prompt_applied:
            # 未装提示词：本地兜底，不发标记
            self._show_whisper(random.choice(FALLBACK_LINES), pick_meme(self.cfg.memes))
            return
        if not self.client.online and not self.client.ping():
            self._show_whisper(random.choice(FALLBACK_LINES), pick_meme(self.cfg.memes))
            return

        trigger = self.cfg.whisper_trigger

        def on_line(line: str) -> None:
            try:
                self.root.after(0, lambda: self._show_whisper(line, pick_meme(self.cfg.memes)))
            except Exception:  # noqa: BLE001 - 窗口已关闭
                pass

        self.asker.ask(trigger, on_line)

    def _show_whisper(self, line: str, meme: Optional[str]) -> None:
        '''显示碎碎念：动画与气泡时长互相独立（对应上游 speak）。'''
        if self._destroyed:
            return
        self._speak_reply(line, fallback_meme=meme)

    def _speak_reply(self, text: str, fallback_meme: Optional[str] = None,
                     animate: bool = True) -> None:
        '''
        模型回复 → 气泡的唯一出口（碎碎念 / 说梦话 / 小功能都走这里）。

        标记一律不显示：`[[anim:...]]` 转成当场表演，`[[meme:...]]` 转成配图；
        模型没指定配图时才用 `fallback_meme`（随机抽的那张）。

        @param text: 模型原文（可能带标记）
        @param fallback_meme: 兜底配图名
        @param animate: 是否触发说话动画
        '''
        if self._destroyed:
            return
        marks = split_marks(text)
        body = marks['text'] or '……'
        if animate:
            self.animator.speak(anim=True)
        if marks['anim']:
            self.play_external(marks['anim'], True)
        meme = marks['meme'] or fallback_meme
        image = self.cfg.meme_path(meme) if meme else None
        self.bubble.show(body, image_path=image, anchor=self._anchor(), duration=self.cfg.bubble_sec)

    def _schedule_sleep_talk(self, sleeping: bool) -> None:
        '''睡觉时说梦话（只在开了碎碎念时生效）。'''
        if self._sleep_talk_job is not None:
            try:
                self.root.after_cancel(self._sleep_talk_job)
            except Exception:  # noqa: BLE001
                pass
            self._sleep_talk_job = None
        if not sleeping or not self.cfg.whisper_enabled or self._destroyed:
            return
        delay_ms = int(max(15.0, self.cfg.sleep_talk_sec) * 1000)
        self._sleep_talk_job = self.root.after(delay_ms, self._sleep_talk_tick)

    def _sleep_talk_tick(self) -> None:
        '''说梦话：同样只发触发词；未装提示词时不说（睡觉时不该乱弹模型请求）。'''
        self._sleep_talk_job = None
        if self._destroyed or not self.animator.sleeping():
            return
        if not self._prompt_applied or not self.client.online:
            self._schedule_sleep_talk(True)
            return

        def on_line(line: str) -> None:
            def show() -> None:
                # 说梦话只弹气泡、不换动画（睡姿不能被打断）
                self._speak_reply(line, animate=False)

            try:
                self.root.after(0, show)
            except Exception:  # noqa: BLE001
                pass

        self.asker.ask(self.cfg.sleep_talk_trigger, on_line)
        # 说梦话只弹气泡、不换动画（睡姿不能被打断）
        self._schedule_sleep_talk(True)

    # ================================================================== 小功能
    def _run_feature_with_arg(self, key: str) -> None:
        '''需要参数的小功能：先问参数，再发触发词。'''
        item = self.cfg.feature(key)
        if item is None:
            return
        hint = item.get('argHint') or '参数'
        value = simpledialog.askstring(
            item.get('label') or key,
            hint + '：',
            parent=self.root,
        )
        if value is None:
            return
        self._run_feature(key, value.strip())

    def _run_feature(self, key: str, arg: str = '') -> None:
        '''
        执行一个小功能：发触发词，等模型按提示词里的规程处理并返回。

        未装提示词时提示先装——否则模型看不懂标记，只会把它当成一句怪话。
        '''
        item = self.cfg.feature(key)
        if item is None:
            return
        if self.animator.sleeping():
            self._say_refuse()
            return
        if not self._prompt_applied:
            self.bubble.show(
                '小功能需要先「装入提示词」（会重置会话）',
                anchor=self._anchor(),
                duration=4.0,
            )
            return
        if not self.client.online and not self.client.ping():
            self.bubble.show('后端未连接，查不了', anchor=self._anchor(), duration=3.0)
            return

        trigger = self.cfg.feature_trigger(key, arg)
        if not trigger:
            return
        label = item.get('label') or key
        self.bubble.show('%s…' % label, anchor=self._anchor(), duration=2.0)

        def on_result(text: str) -> None:
            line = (text or '').strip() or ('没查到结果呢' if text == '' else text)

            def show() -> None:
                self._speak_reply(line, animate=False)

            try:
                self.root.after(0, show)
            except Exception:  # noqa: BLE001
                pass

        self.asker.ask(trigger, on_result)

    # ================================================================== 对话
    def _open_chat(self) -> None:
        '''打开对话窗（单例）。'''
        from .chat import open_chat

        open_chat(self.root, self.cfg, self.client, pet=self)

    # ================================================================== 外部驱动
    def apply_work_state(self, state: Optional[str]) -> None:
        '''外部（工作状态探测）推进档位。'''
        if not self.cfg.work_status_enabled:
            return
        self.animator.set_work_status(state)

    def _on_ask_state(self, state: str) -> None:
        '''
        自己那一轮的 state → 工作状态通道 A。

        由 QuickAsker 在后台线程调用（只传状态、不碰文本）。
        后端状态机是权威的：queued=排队、running=生成中、done/expired=结束。

        @param state: answer_by_ts 返回的 state
        '''
        if self.work_probe is None:
            return
        try:
            self.work_probe.feed(state)
        except Exception:  # noqa: BLE001 - 状态回传失败不该影响问答
            pass

    def play_external(self, name: str, once: bool = True) -> bool:
        '''外部点播（对话动作联动 / 其他插件）。'''
        return self.animator.play_animation(name, once)

    def show_text(self, text: str, image_path: Optional[str] = None, duration: Optional[float] = None) -> None:
        '''外部弹气泡（标记会被剥离，动作当场演，配图可来自标记）。'''
        if self._destroyed:
            return
        marks = split_marks(text)
        if marks['anim']:
            self.play_external(marks['anim'], True)
        path = image_path or (self.cfg.meme_path(marks['meme']) if marks['meme'] else None)
        self.bubble.show(
            marks['text'] or '……',
            image_path=path,
            anchor=self._anchor(),
            duration=self.cfg.bubble_sec if duration is None else duration,
        )

    # ================================================================== 退出
    def _quit(self) -> None:
        '''退出：销毁窗口并结束主循环。'''
        self.destroy()
        try:
            self.root.quit()
        except Exception:  # noqa: BLE001
            pass

    def destroy(self) -> None:
        '''释放全部资源。'''
        if self._destroyed:
            return
        self._destroyed = True
        for job in (self._tick_job, self._whisper_job, self._sleep_talk_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:  # noqa: BLE001
                    pass
        self._tick_job = self._whisper_job = self._sleep_talk_job = None
        if self.work_probe is not None:
            try:
                self.work_probe.stop()
            except Exception:  # noqa: BLE001
                pass
            self.work_probe = None
        try:
            self.playback.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.bubble.destroy()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.win.destroy()
        except Exception:  # noqa: BLE001
            pass
