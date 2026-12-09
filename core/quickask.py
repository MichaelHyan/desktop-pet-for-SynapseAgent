# -*- coding: utf-8 -*-
'''
一次「投递 → 按 ts 轮询 → 收齐文本」的最小封装。
================================================================
碎碎念、说梦话、小功能（天气 / 黄历）、对话窗都走这一条链路：
  * 只发**一句触发词**（如 `（碎碎念）`、`（天气 北京）`），
    要做的事写在统一提示词里（见 promptkit.py）；
  * 在 ts 世代内逐段取，直到后端真的取空；
  * 单飞：同一实例同时只允许一个请求，避免连点把对话队列堆满。

**收尾必须「取到空」，不能「补一次就停」**
  `state == done` 的含义是「worker 跑完、状态机回待机」，它是**即时**信号，
  但**不等于输出缓冲已经取空**——`msg_stack` 里可能还压着若干段。

  早期实现是「终态后再取一次就 break」，于是后端分 5 段时只显示 4 段，
  最后一段被静默丢掉（用户看到的现象就是「只返回四次消息」）。

  现在的规则：
    · 未到终态 → 继续取（有文本就回调）；
    · 到终态 → 继续取，**连续 `drain_rounds` 次拿到空**才收工；
    · 但「排空」本身有硬上限 `drain_max_rounds`：万一后端异常地在终态后
      持续返回非空，没有它就会拼到 wait_limit 超时（同一段被重复拼几十遍）；
    · 后端不可达（ok=False）→ 立即收工，不空转等满等待上限。

**顺手喂工作状态**：每轮轮询把 `state` 交给 `on_state`（只传状态、不碰文本），
由 WorkStatusProbe 的通道 A 记成档位。不必另开轮询——`answer_by_ts` 是消费式的，
多开一条会把文本抢走。
'''

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from .client import BackendClient, strip_tool_call

#: 等待回复的上限（秒）：后端可能排队很久，超时就放弃这一轮。
WAIT_LIMIT_SEC = 90.0

#: 未到终态时的轮询间隔（秒）。
POLL_INTERVAL_SEC = 0.4

#: 终态后的「排空」轮询间隔（秒）：更短，尽快确认取空。
DRAIN_INTERVAL_SEC = 0.15

#: 终态后连续拿到几次空才认定真的取空了。
#: 取 3 是折中：够挡住「后端刚 done 但下一段还没落进缓冲」的竞态，
#: 又不至于每轮都白等太久（3 × 0.15s ≈ 0.45s）。
DRAIN_ROUNDS = 3

#: 终态后**最多**再取多少轮（硬上限，防呆）。
#: 正常情况下连续 DRAIN_ROUNDS 次空就收工，这个上限碰不到；
#: 但如果后端异常地在终态后持续返回非空，没有它就只会拼到
#: wait_limit 超时——表现为同一段内容被重复拼几十遍。
DRAIN_MAX_ROUNDS = 20


def collect_reply(
    client: BackendClient,
    ts: str,
    wait_limit: float = WAIT_LIMIT_SEC,
    poll: float = POLL_INTERVAL_SEC,
    on_state: Optional[Callable[[str], None]] = None,
    on_chunk: Optional[Callable[[str], None]] = None,
    drain_rounds: int = DRAIN_ROUNDS,
    drain_max_rounds: int = DRAIN_MAX_ROUNDS,
) -> str:
    '''
    把某一世代（ts）的输出收齐成一段文本。

    @param client: 后端客户端
    @param ts: ask 返回的世代号
    @param wait_limit: 最长等待秒数（含排空阶段）
    @param poll: 未到终态时的轮询间隔秒数
    @param on_state: 每次拿到 state 时回调（喂工作状态通道 A）
    @param on_chunk: 每拿到一段非空文本时回调（对话窗用它流式上屏）
    @param drain_rounds: 终态后连续几次空才收工
    @param drain_max_rounds: 终态后最多再取几轮（硬上限，防后端异常时无限拼接）
    @returns: 拼好的文本；超时或后端异常时可能是空串
    '''
    buf = []
    deadline = time.time() + max(1.0, float(wait_limit))
    empty_streak = 0          # 终态后连续空响应计数
    reached_end = False       # 是否已进入终态
    drain_used = 0            # 终态后已取的轮数（硬上限用）

    def report_state(state: str) -> None:
        if on_state is None:
            return
        try:
            on_state(state)
        except Exception:  # noqa: BLE001 - 状态回调的异常不该影响取文本
            pass

    def emit(chunk: str) -> None:
        buf.append(chunk)
        if on_chunk is None:
            return
        try:
            on_chunk(chunk)
        except Exception:  # noqa: BLE001 - 上屏异常不该影响继续取
            pass

    while time.time() < deadline:
        info = client.answer_by_ts(ts)
        state = str(info.get('state') or 'unknown')
        report_state(state)

        # 后端不可达：立即收工，别空转等满等待上限
        if not info.get('ok'):
            break

        chunk = strip_tool_call(info.get('text') or '')
        if chunk:
            emit(chunk)
            empty_streak = 0
        else:
            empty_streak += 1

        if state in ('done', 'expired', 'foreign'):
            # foreign：该世代不属于本设备，服务端拒取，视同终态收工
            reached_end = True
            drain_used += 1
            # 终态后继续取：连续拿到 drain_rounds 次空就收工；
            # 同时受 drain_max_rounds 硬上限保护（防后端异常时无限拼接）
            if empty_streak >= max(1, int(drain_rounds)):
                break
            if drain_used >= max(1, int(drain_max_rounds)):
                break
            time.sleep(DRAIN_INTERVAL_SEC)
            continue

        # 未到终态：正常节奏继续
        empty_streak = 0
        time.sleep(max(0.05, float(poll)))

    _ = reached_end  # 保留语义位置（未进终态也可返回已取到的内容）
    return ''.join(buf).strip()


class QuickAsker:
    '''
    单飞的「问一句、等结果」。

    用法：`ask(message, on_result)` → `on_result(text)` 在后台线程被调用，
    调用方负责把结果搬回 UI 线程（Tk 里用 `root.after(0, ...)`）。
    '''

    def __init__(
        self,
        client: BackendClient,
        wait_limit: float = WAIT_LIMIT_SEC,
        poll: float = POLL_INTERVAL_SEC,
        on_state: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.client = client
        self.wait_limit = float(wait_limit)
        self.poll = float(poll)
        self.on_state = on_state
        self._busy = False
        self._lock = threading.Lock()

    @property
    def busy(self) -> bool:
        '''是否有一轮在跑。'''
        with self._lock:
            return self._busy

    def ask(self, message: str, on_result: Callable[[str], None]) -> bool:
        '''
        投递一条消息并异步取回结果。

        @param message: 触发词或用户输入
        @param on_result: 结果回调（可能收到空串）
        @returns: True = 已发车；False = 上一轮还没回来（本次跳过）
        '''
        with self._lock:
            if self._busy:
                return False
            self._busy = True
        threading.Thread(
            target=self._worker,
            args=(message, on_result),
            name='dsh-pet-quickask',
            daemon=True,
        ).start()
        return True

    def _worker(self, message: str, on_result: Callable[[str], None]) -> None:
        '''投递 → 轮询 → 回调。'''
        text = ''
        try:
            ts = self.client.ask(message)
            if ts:
                text = collect_reply(
                    self.client,
                    ts,
                    self.wait_limit,
                    self.poll,
                    on_state=self.on_state,
                )
            elif self.on_state is not None:
                # 投递失败：明确告诉状态机这一轮没起来
                try:
                    self.on_state('expired')
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001 - 后端不可用不应炸线程
            print('[dsh-pet] 问答失败: %s' % e)
            text = ''
        finally:
            with self._lock:
                self._busy = False
        try:
            on_result(text)
        except Exception:  # noqa: BLE001 - 回调里的异常不该影响下一轮
            pass