# -*- coding: utf-8 -*-
'''
表演与配图标记的统一解析。
================================================================
模型输出里的指令标记形如：

    [[anim:动作名]]     让桌宠当场演一段
    [[meme:表情包名]]   弹一张带图气泡

它们**不能显示给主人**。早先只有对话窗做了正则剥离，碎碎念 / 说梦话 /
小功能直接把模型原文塞进气泡，于是气泡里出现了「[[anim:悠闲哼歌]]」
这种字面量——这就是本次要修的问题。

**为什么还需要 MarkBuffer**
对话窗是流式上屏的，后端会把一句话切成多段推过来。如果正好在某一段里
切断标记（第一段拿到 `[[an`、第二段拿到 `im:吃西瓜]]`），逐段跑正则谁都
匹配不到，半截标记就漏上了屏。解决办法是**扣住尾巴**：

    feed(chunk) → 只返回「已经确定安全」的正文；
                  末尾可能是半个标记的部分留在缓冲里，等下一段来拼；
    flush()     → 收尾：缓冲里剩下的不再等了，能解析就解析，剩下当正文。

扣留上限 `max_hold`：`[[` 之后超过这么多字符还没闭合，就认定它不是标记
（模型真写了两个方括号而已），原样放出去，避免把正常文字吞掉。

标记名会被记进 `anims` / `memes`（按出现顺序、去重），由调用方在收尾后
统一取用——一条回复最多演一个动作、弹一张图。
'''

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

#: 动作标记
_ANIM_RE = re.compile(r'\[\[\s*anim\s*:\s*([^\]\n]+?)\s*\]\]', re.IGNORECASE)
#: 配图标记
_MEME_RE = re.compile(r'\[\[\s*meme\s*:\s*([^\]\n]+?)\s*\]\]', re.IGNORECASE)

#: 标记起始符（两个左方括号）
_OPEN = '[' * 2
#: 标记终止符（两个右方括号）
_CLOSE = ']' * 2

#: 默认扣留上限：`[[` 之后超过这么多字符还没闭合，就不当它是标记
DEFAULT_MAX_HOLD = 64


def _collect(text: str) -> Tuple[str, List[str], List[str]]:
    '''
    剥离全部标记。

    @param text: 原文
    @returns: (干净正文, 动作名列表, 配图名列表)
    '''
    body = text or ''
    anims = [m.group(1).strip() for m in _ANIM_RE.finditer(body)]
    memes = [m.group(1).strip() for m in _MEME_RE.finditer(body)]
    clean = _ANIM_RE.sub('', body)
    clean = _MEME_RE.sub('', clean)
    return clean, [a for a in anims if a], [m for m in memes if m]


def split_marks(text: str) -> Dict[str, Any]:
    '''
    一次性解析整段文本（气泡、兜底台词这类「已经拿到全文」的场合用它）。

    @param text: 原文
    @returns: {text: 干净正文, anim: 首个动作或 None, meme: 首个配图或 None,
               anims: 全部动作, memes: 全部配图}
    '''
    clean, anims, memes = _collect(text)
    return {
        'text': clean.strip(),
        'anim': anims[0] if anims else None,
        'meme': memes[0] if memes else None,
        'anims': anims,
        'memes': memes,
    }


def strip_marks(text: str) -> str:
    '''
    只取干净正文（气泡出口用：标签一律不显示）。

    @param text: 原文
    @returns: 去掉标记并去掉首尾空白的正文
    '''
    return _collect(text)[0].strip()


def _split_hold(text: str, max_hold: int) -> Tuple[str, str]:
    '''
    把「末尾可能还没写完的标记」切出来，剩下的立刻放行。

    @param text: 待处理缓冲
    @param max_hold: 扣留上限（超过就认定不是标记）
    @returns: (可以放行的前缀, 需要继续扣留的后缀)
    '''
    if not text:
        return '', ''
    # 1) 最后一个 [[… 之后没有闭合：整段扣住，等下一段来补
    idx = text.rfind(_OPEN)
    if idx >= 0:
        tail = text[idx:]
        if _CLOSE not in tail and len(tail) <= max_hold:
            return text[:idx], tail
    # 2) 尾巴只剩一个 '['：可能是 [[ 的前半截（也可能只是正文里的方括号）
    if len(text) >= 1 and text.endswith('[') and not text.endswith(_OPEN):
        return text[:-1], '['
    return text, ''


class MarkBuffer:
    '''
    流式标记解析：喂一段、还一段干净正文。

    标记本身被记在 `anims` / `memes` 里，调用方在 `flush()` 之后统一取用。
    '''

    def __init__(self, max_hold: int = DEFAULT_MAX_HOLD) -> None:
        self._pending = ''
        self._max_hold = max(8, int(max_hold))
        self.anims: List[str] = []
        self.memes: List[str] = []

    # ------------------------------------------------------------------ 便捷
    @property
    def anim(self) -> Optional[str]:
        '''首个动作名（没有则 None）。'''
        return self.anims[0] if self.anims else None

    @property
    def meme(self) -> Optional[str]:
        '''首个配图名（没有则 None）。'''
        return self.memes[0] if self.memes else None

    # ------------------------------------------------------------------ 流式
    def feed(self, chunk: str) -> str:
        '''
        喂一段新文本。

        @param chunk: 后端推来的一段
        @returns: 可以立刻上屏的干净正文（可能是空串）
        '''
        if chunk:
            self._pending += chunk
        if not self._pending:
            return ''
        safe, self._pending = _split_hold(self._pending, self._max_hold)
        if not safe:
            return ''
        return self._drain(safe)

    def flush(self) -> str:
        '''
        收尾：缓冲里剩下的一次性处理掉。

        @returns: 剩余正文（半截标记在这里被剥掉，不会漏给主人）
        '''
        rest, self._pending = self._pending, ''
        if not rest:
            return ''
        return self._drain(rest)

    # ------------------------------------------------------------------ 内部
    def _drain(self, text: str) -> str:
        '''剥标记、记名字，返回正文。'''
        clean, anims, memes = _collect(text)
        for name in anims:
            if name not in self.anims:
                self.anims.append(name)
        for name in memes:
            if name not in self.memes:
                self.memes.append(name)
        return clean