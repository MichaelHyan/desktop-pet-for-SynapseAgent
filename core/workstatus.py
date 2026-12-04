# -*- coding: utf-8 -*-
'''
工作状态探测：双通道合并成档位动画。
================================================================
**能做什么、不能做什么，这里说清。**

dsh-pet 是 DSH 插件，能收到结构化会话事件（turn/start、tool/call、tool/result、
approval/asked、turn/end），所以它的 6 个档位全部有真实来源。
SynapseAgent 后端只有文本 + 一个**轮次级状态机**，没有工具/审批事件。

本插件用**两条通道**尽量贴近：

  ── 通道 A（精确）：自己 ask 过的那一轮 ──────────────────────────
  每次 ask 会拿到 ts；此后在 `answer_by_ts` 的返回里带着该轮自己的 state：
      queued   排在队列里还没轮到   → index 0 thinking
      running  正在生成             → index 1 working
      done     本轮跑完             → index 4 success
      expired  世代已被淘汰         → 空闲
  这是**权威状态**，不用猜。QuickAsker 每次轮询顺手把 state 喂给本模块
  （只记状态、不碰文本，所以不会和取文本抢条目）。

  ── 通道 B（侧听）：你在 CLI 里敲的那一轮 ────────────────────────
  桌宠不知道 CLI 消息的 ts，只能拿**假 ts** 去问 `answer_by_ts`：
  后端回 expired，但**照样带回 backend 工况**（cnm / worker / pending / msg_stack），
  且不消费任何真实世代的内容。
      worker=true              → index 1 working
      cnm=1 且 pending>0       → index 0 thinking
      忙 → 闲                  → index 4 success（无法区分正常完成与出错）

  ── 合并规则 ───────────────────────────────────────────────────
  通道 A 有在飞的请求时**优先**（那是我们自己的轮次，状态最准）；
  其它时候用通道 B 侧听 CLI。

  仍缺三档（后端不给信号，永远触发不了）：
      index 2 result   （工具完成回整理）
      index 3 waiting  （等待批准）
      index 5 error    （出错 / 达上限）
'''

from __future__ import annotations

import threading
import time
from typing import Dict, Optional

from .client import BackendClient

#: 后端 state → 档位名
_STATE_MAP: Dict[str, str] = {
    'queued': 'thinking',
    'running': 'working',
}

#: 终态：本轮结束
_DONE_STATES = ('done', 'expired')


class WorkStatusProbe:
    '''
    合并双通道的工作状态。

    调用方从 UI 线程 `poll()` 取「有变化就报」的档位；
    QuickAsker 在后台线程 `feed(state)` 喂通道 A。
    两者共用一把锁，互不阻塞（都是极短的临界区）。
    '''

    def __init__(self, client: BackendClient, interval: float = 2.0) -> None:
        self.client = client
        self.interval = max(0.5, float(interval))
        self._lock = threading.Lock()
        #: 通道 B 折叠出来的状态（None = 空闲）
        self._probe_state: Optional[str] = None
        #: 通道 A：是否有自己发起的请求在飞
        self._self_busy = False
        #: 通道 A 最近一次的档位
        self._self_state: Optional[str] = None
        #: 待上报的档位（消费即清）
        self._pending_emit: Optional[str] = None
        #: 通道 B 上一拍是否忙（用于「忙 → 闲」判完成）
        self._last_probe_busy = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        '''起后台线程（通道 B）。'''
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='dsh-pet-workstatus', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        '''停后台线程。'''
        self._stop.set()
        self._thread = None

    # ------------------------------------------------------------------ 通道 A
    def feed(self, state: str) -> None:
        '''
        喂入「自己那一轮」的 state（由 QuickAsker 每次轮询调用）。

        @param state: answer_by_ts 返回的 state（queued/running/done/expired）
        '''
        st = str(state or '').lower()
        with self._lock:
            if st in _STATE_MAP:
                self._self_busy = True
                self._self_state = _STATE_MAP[st]
                self._pending_emit = self._self_state
                return
            if st in _DONE_STATES:
                # 自己这一轮结束：报 success，并交还控制权给通道 B
                was_busy = self._self_busy
                self._self_busy = False
                self._self_state = None
                if was_busy:
                    self._pending_emit = 'success'

    # ------------------------------------------------------------------ 通道 B
    def _loop(self) -> None:
        '''按间隔侧听后端工况；通道 A 在飞时跳过（A 的状态更准）。'''
        while not self._stop.is_set():
            try:
                with self._lock:
                    self_busy = self._self_busy
                if not self_busy:
                    info = self.client.probe()
                    state = self._fold(info)
                    with self._lock:
                        if self._self_busy:
                            pass  # 这期间通道 A 抢占了，本拍结果作废
                        elif state != self._probe_state:
                            self._probe_state = state
                            if state is not None:
                                self._last_probe_busy = True
                                self._pending_emit = state
                            elif self._last_probe_busy:
                                # 忙 → 闲 = 一轮结束。后端不给结束原因，只能按完成处理
                                self._last_probe_busy = False
                                self._pending_emit = 'success'
            except Exception:  # noqa: BLE001 - 探测失败不该让线程死掉
                pass
            self._stop.wait(self.interval)

    @staticmethod
    def _fold(info: Dict[str, object]) -> Optional[str]:
        '''
        后端工况 → 档位名。

        @returns: 'thinking' / 'working' / None（空闲）
        '''
        if not info.get('ok'):
            return None
        cnm = int(info.get('cnm') or 0)
        worker = bool(info.get('worker'))
        pending = int(info.get('pending') or 0)
        if worker:
            return 'working'
        if cnm and pending > 0:
            return 'thinking'
        return None

    # ------------------------------------------------------------------ 取用
    def poll(self) -> Optional[str]:
        '''
        取一次「有变化就报」的档位。

        @returns: 需要应用的新档位（'success' 表示刚完成）；无变化返回 None
        '''
        with self._lock:
            emit = self._pending_emit
            self._pending_emit = None
        return emit

    def current(self) -> Optional[str]:
        '''当前档位（不消费，供调试 / 自检）。'''
        with self._lock:
            if self._self_busy:
                return self._self_state
            return self._probe_state

    def set_interval(self, interval: float) -> None:
        '''调整侧听间隔（配置热重载时用）。'''
        self.interval = max(0.5, float(interval))


def now_ts() -> float:
    '''统一时间源（秒），便于测试替换。'''
    return time.time()