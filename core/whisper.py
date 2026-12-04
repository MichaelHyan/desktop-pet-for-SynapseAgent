# -*- coding: utf-8 -*-
'''
碎碎念 / 说梦话：只发一句触发词，怎么做由统一提示词规定。
================================================================
与旧实现的区别（回应「不需要单独输入的碎碎念提示词」这条要求）：

  * 旧：每次现拼「你是……请只说一句、不要用工具、20 字以内」整段塞进去。
  * 新：只发 `（碎碎念）` / `（说梦话）` 这**一个标记**，
    人设与做法已由 promptkit 一次性装进会话（见 promptkit.py）。

前置条件：提示词必须已经装进后端（`prompt.overwriteEnabled = true` 时启动即装，
或右键菜单「重载提示词」手动装）。没装时触发词对后端没有意义，所以：

  * 未装 → 直接用本地台词兜底，**不往会话里发无意义的标记**；
  * 已装 → 走 QuickAsker，拿回来就弹气泡。
'''

from __future__ import annotations

import random
from typing import Callable, Dict, List, Optional

from .client import BackendClient
from .quickask import QuickAsker

#: 后端不可用 / 提示词未装时的兜底碎碎念（纯本地随机）。
FALLBACK_LINES: List[str] = [
    '主人今天也要加油哦～',
    '唔……有点无聊呢。',
    '要不要休息一下呀？',
    '我一直在这里陪着你呢。',
    '窗外好像很热闹的样子。',
]


class Whisperer:
    '''
    发触发词、收回话。

    一次只跑一轮：上一句还没回来就跳过这一拍，不排队堆积。
    '''

    def __init__(
        self,
        client: BackendClient,
        trigger: str,
        on_line: Optional[Callable[[str], None]] = None,
        wait_limit: float = 90.0,
    ) -> None:
        self._asker = QuickAsker(client, wait_limit=wait_limit)
        self.trigger = trigger or '（碎碎念）'
        self.on_line = on_line

    @property
    def busy(self) -> bool:
        '''是否有一轮在跑。'''
        return self._asker.busy

    def request(self, callback: Optional[Callable[[str], None]] = None) -> bool:
        '''
        要一句话。

        @param callback: 拿到后的回调；None 则用构造时的 on_line
        @returns: True = 已发车；False = 上一轮还没回来
        '''
        cb = callback or self.on_line
        return self._asker.ask(self.trigger, lambda text: self._deliver(cb, text))

    @staticmethod
    def _deliver(cb: Optional[Callable[[str], None]], text: str) -> None:
        '''回调；空结果用本地台词补一句，避免气泡什么都没有。'''
        line = (text or '').strip() or random.choice(FALLBACK_LINES)
        if cb is None:
            return
        try:
            cb(line)
        except Exception:  # noqa: BLE001
            pass


def pick_meme(memes: Dict[str, str]) -> Optional[str]:
    '''
    碎碎念随机配图：从表情包池随机抽一个名字。

    dsh-pet 的碎碎念是「随口一句、没有上下文」，所以按随机抽（对话才由模型选）。
    @returns: 表情包名；池空返回 None
    '''
    if not memes:
        return None
    return random.choice(list(memes.keys()))


def fallback_line() -> str:
    '''取一句本地兜底台词。'''
    return random.choice(FALLBACK_LINES)