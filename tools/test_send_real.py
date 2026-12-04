# -*- coding: utf-8 -*-
'''
真实后端端到端：验证「对话窗发出去的就是原话」。
================================================================
上一轮 `test_chat_layout.py` 用假 client 证明了 `send()` 不会改写内容。
但那只是插件内部的自证，不能排除「client 层又加了料」。

本脚本做端到端实证：
  1. 用对话窗同一套构造（`ChatWindow._worker` 的净效果 = `client.ask(text)`）
     把一条带标记的测试消息投给真后端；
  2. 用后端 `query_ts` 回查这条消息的**输入原文**（只读，不消费）；
  3. 逐字符对比：原文必须与发出去的一模一样，多一个字符即失败。

`query_ts` 是后端为「回查某个世代收到了什么」提供的接口，
不消费任何输出，所以不会把回复抢走。

会真的往你的会话发一条消息（这是端到端测试的代价），
消息带明显前缀，便于你识别；回复不取，留给后端自己收尾。

用法：
    python tools/test_send_real.py
'''

import json
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

#: 测试消息：带辨识前缀，且刻意包含会被误伤的特殊字符
TEST_MESSAGE = '【桌宠输入测试2】只回复这两个字：收到'


def fail(msg: str) -> int:
    '''打印失败并返回退出码。'''
    print('  [FAIL] %s' % msg)
    return 1


def ok(msg: str) -> None:
    '''打印通过项。'''
    print('  [OK]   %s' % msg)


def main() -> int:
    '''投递 → 回查 → 逐字对比。'''
    from core.client import BackendClient

    print('=== 真实发送端到端测试 ===')
    print('  测试消息：%r' % TEST_MESSAGE)
    print('  长度：%d 字符' % len(TEST_MESSAGE))

    client = BackendClient('http://127.0.0.1:56700/cnmd', 20.0)

    if not client.ping():
        return fail('后端不在线，无法测试（先启动 SynapseAgent）')
    ok('后端在线')

    # ---- 1) 投递（与对话窗 send() 的净效果一致：就是这一句，不加任何东西）
    ts = client.ask(TEST_MESSAGE)
    if not ts:
        return fail('ask 没拿到 ts')
    ok('已投递，ts=%s' % ts)

    # ---- 2) 按 ts 回查输入原文（只读，不消费输出）
    time.sleep(0.3)
    raw = client._post({
        'method': 'query_ts',
        'params': {'ts': ts},
    })
    if not isinstance(raw, dict):
        return fail('query_ts 返回不是对象：%r' % (raw,))

    # 兼容包装结构 {ok, result:{...}}
    flat = raw.get('result') if isinstance(raw.get('result'), dict) else raw
    print('  [RAW]  query_ts → %s' % json.dumps(flat, ensure_ascii=False))

    if not flat.get('found'):
        return fail('后端说找不到这个 ts（registry 里没有）')

    recorded = str(flat.get('content') or '')
    source = str(flat.get('source') or '')

    # ---- 3) 逐字对比
    print('\n  --- 对比 ---')
    print('  发出：%r' % TEST_MESSAGE)
    print('  记录：%r' % recorded)
    print('  来源：%r' % source)

    if recorded != TEST_MESSAGE:
        extra = len(recorded) - len(TEST_MESSAGE)
        print('  [FAIL] 记录内容与发出的不一致！多出 %d 字符' % extra)
        # 找出第一处差异，方便定位
        for i, (a, b) in enumerate(zip(TEST_MESSAGE, recorded)):
            if a != b:
                print('         第 %d 字符起开始不同：发出 %r / 记录 %r' % (i, a, b))
                break
        else:
            print('         记录有多余尾部：%r' % recorded[len(TEST_MESSAGE):][:200])
        client.close()
        return 1
    ok('记录内容与发出内容**逐字符完全一致**（零附加）')

    if source not in ('net', 'cli'):
        print('  [WARN] source=%r 不是预期的 net/cli，但内容已核对一致' % source)
    else:
        ok('来源标记 = %r（网络投递）' % source)

    # ---- 4) 顺手报一下这一轮的状态机（不消费输出）
    state = client.answer_by_ts(ts)
    ok('该轮状态：state=%s busy=%s' % (state.get('state'), state.get('busy')))
    if state.get('text'):
        print('  [INFO] 已有一小段回复在路上（%d 字），未消费' % len(state.get('text') or ''))

    client.close()
    print('\n=== 端到端通过：对话窗发出去的就是你敲的原话 ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())