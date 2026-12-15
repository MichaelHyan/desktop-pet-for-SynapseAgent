# -*- coding: utf-8 -*-
'''
SynapseAgent 后端客户端
================================================================
只封装 README_for_addon.md 里**真实存在**的接口：

  ping          连通性测试
  ask           投递一条消息，返回该轮对话的 ts（世代号）
  answer_by_ts  按 ts 取该世代的下一段输出（推荐）
  answer(rp/rl) 旧方式，从网络缓冲取（会与 answer_by_ts 抢条目，故本插件不用）

**返回结构有两层（实测确认）**：README 的示例写的是扁平结构
`{"status": 0, "response": ""}`，但真实后端返回的是包装结构
`{"ok": true, "result": {"status": 0, "response": ""}}`。
两种都要认——否则 ping 判不出在线、answer_by_ts 取不到 state/text，
表现出来就是「后端明明开着，插件却当它离线」。
统一由 {@link _unwrap} 剥一层，其余代码只面对扁平字段。

工作状态探测用的是 answer_by_ts 的一个副作用：拿一个**不存在的 ts** 去问，
后端回 state=expired，同时**照样带回 backend 工况**（cnm / worker /
pending / msg_stack），且不消费任何真实世代的内容。这是后端唯一一处
能无副作用读到「Agent 此刻忙不忙」的地方，所以 {@link BackendClient.probe}
就基于它实现。

刻意**不实现**的能力（后端没有，插件里标为不支持）：
  * 结构化事件流（turn/start、tool/call、approval/asked）：后端只回文本，
    没有事件通道，所以工作状态只能按 worker/pending 粗粒度推断。
  * 取消正在生成的回复：后端只有 #p / #pause 释放 mslock，语义是暂停而非取消。
  * 会话列表 / 历史读取 / 打断：都没有对应接口。

线程安全：requests.Session 在 CPython 下并发读是安全的，但这里仍加锁，
避免 ask 与 answer 交错写同一连接池时出现 keep-alive 竞争。
'''

from __future__ import annotations

import json
import os
import threading
import uuid
from typing import Any, Dict, Optional

import requests

DEFAULT_URL = 'http://127.0.0.1:56700/cnmd'

#: 本进程的随机设备标识：插件启动时生成一次，进程退出即失效。
#: 服务端据此把「谁能取走哪条回复」限定在发起方。
DEVICE_ID = 'dsh-pet-' + uuid.uuid4().hex[:12]
_HEADERS = {'Content-Type': 'application/json; charset=utf-8',
            'X-Device-Id': DEVICE_ID}
_TOKEN = (os.environ.get('SYNAPSE_TOKEN') or '').strip()
if _TOKEN:
    _HEADERS['X-Synapse-Token'] = _TOKEN

#: 用拼接构造标签，避免源码里出现字面量工具标签
_TAG_OPEN = '<' + 'tool_call>'
_TAG_CLOSE = '<' + '/' + 'tool_call>'

#: 探测用的假 ts：任何真实世代都不会是它，后端一律回 expired
PROBE_TS = '0'


def strip_tool_call(text: str) -> str:
    '''去掉工具调用标签，返回可直接显示的纯文本。'''
    if not text:
        return ''
    out = []
    i = 0
    while True:
        s = text.find(_TAG_OPEN, i)
        if s < 0:
            out.append(text[i:])
            break
        out.append(text[i:s])
        e = text.find(_TAG_CLOSE, s)
        if e < 0:
            break
        i = e + len(_TAG_CLOSE)
    return ''.join(out).strip()


def _unwrap(data: Any) -> Dict[str, Any]:
    '''
    剥掉 `{ok, result:{...}}` 这层包装，返回扁平字段字典。

    @param data: 后端原始 JSON
    @returns: 扁平字段；形状不对时返回空字典（调用方按「不可用」处理）
    '''
    if not isinstance(data, dict):
        return {}
    result = data.get('result')
    if isinstance(result, dict):
        return result
    return data


class BackendClient:
    '''
    cnmd 接口的最小封装。

    所有方法都不抛异常：连接失败返回失败标识，让调用方按「后端不在线」处理，
    而不是让插件崩掉——端口占用时后端本来就不会开网络服务，这是预期情况。
    '''

    def __init__(self, url: str = DEFAULT_URL, timeout: float = 15.0) -> None:
        self.url = url or DEFAULT_URL
        self.timeout = float(timeout or 15.0)
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._online = False

    # ------------------------------------------------------------------ 底层
    def _post(self, body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        '''POST 一条 JSON；失败返回 None（并标记离线）。'''
        try:
            with self._lock:
                resp = self._session.post(
                    self.url,
                    data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                    headers=_HEADERS,
                    timeout=self.timeout,
                )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return None
            self._online = True
            return data
        except Exception:  # noqa: BLE001 - 后端不在线是常态
            self._online = False
            return None

    # ------------------------------------------------------------------ 接口
    @property
    def online(self) -> bool:
        '''最近一次请求是否成功（不代表语义正确，只代表连得上）。'''
        return self._online

    def ping(self) -> bool:
        '''
        连通性测试。

        认扁平与包装两种结构：只要剥出来的字段里有 `status` 就算在线。
        '''
        data = self._post({'method': 'ping'})
        if not isinstance(data, dict):
            return False
        # 包装结构里 ok=false 表示后端自己报了失败，此时即使有 result 也不算健康
        if data.get('ok') is False:
            return False
        return 'status' in _unwrap(data)

    def ask(self, content: str) -> Optional[str]:
        '''
        投递一条消息。

        @param content: 消息正文
        @returns: 该轮对话的 ts；失败返回 None
        '''
        data = self._post({'method': 'ask', 'params': {'content': content}})
        if not isinstance(data, dict) or data.get('ok') is False:
            return None
        ts = _unwrap(data).get('ts')
        return str(ts) if ts else None

    def answer_by_ts(self, ts: str) -> Dict[str, Any]:
        '''
        按时间戳取该世代的下一段输出。

        @returns: 归一化字典，字段恒存在：
            text    本段文本（可能为空）
            state   queued / running / done / expired / unknown
            current 后端当前活跃的 ts
            busy    后端是否仍在处理（state 不是 done/expired）
            backend 后端工况（cnm/worker/pending/msg_stack），取不到给空字典
            ok      这次请求是否连上了后端
        '''
        empty = {'text': '', 'state': 'unknown', 'current': '', 'busy': True,
                 'empty': True, 'backend': {}, 'ok': False}
        data = self._post({'method': 'answer_by_ts', 'params': {'ts': ts}})
        if not isinstance(data, dict) or data.get('ok') is False:
            return empty
        flat = _unwrap(data)
        state = str(flat.get('state') or 'unknown')
        backend = flat.get('backend')
        return {
            'text': str(flat.get('response') or ''),
            'state': state,
            'current': str(flat.get('current') or ''),
            'busy': state not in ('done', 'expired', 'foreign'),
            'empty': bool(flat.get('empty')),
            'backend': backend if isinstance(backend, dict) else {},
            'ok': True,
        }

    def probe(self) -> Dict[str, Any]:
        '''
        无副作用读取后端工况。

        拿一个假 ts 去问 answer_by_ts：后端回 expired，但 backend 字段照样带回
        cnm / worker / pending / msg_stack。这条路径不消费任何真实世代的输出，
        所以可以随便轮询。

        @returns: {ok, cnm, worker, pending, msgStack}；连不上时 ok=False
        '''
        data = self.answer_by_ts(PROBE_TS)
        backend = data.get('backend') or {}
        try:
            pending = int(backend.get('pending') or 0)
        except (TypeError, ValueError):
            pending = 0
        try:
            msg_stack = int(backend.get('msg_stack') or 0)
        except (TypeError, ValueError):
            msg_stack = 0
        return {
            'ok': bool(data.get('ok')),
            'cnm': int(backend.get('cnm') or 0),
            'worker': bool(backend.get('worker')),
            'pending': pending,
            'msgStack': msg_stack,
        }

    def close(self) -> None:
        '''释放连接池。'''
        try:
            self._session.close()
        except Exception:  # noqa: BLE001
            pass