# -*- coding: utf-8 -*-
'''
分段收尾测试：证明「不会只显示前 N 段」。
================================================================
用**假后端**（不连真服务、不往会话发消息）精确复现那个坑。

场景设计（每个都断言「拼出来的 == 全部段落的拼接」）：

  A 迟到段   done 先到，第 5 段隔两拍才落进缓冲
             —— 这正是用户看到「只返回四次消息」的成因
  B 正常收尾 done 之后连续几次空
  C 单段     一段就结束
  D 不可达   ok=False 必须立刻收工，不空转
  E 夹空段   流式输出中途有空段
  F 异常粘住 终态后**持续**返回非空（防呆硬上限必须兜住）

**测试桩的关键约束**：脚本耗尽后**一律返回空 + 保持最后状态**，
绝不能「重复最后一项」——那会让 `done + 有文本` 无限循环，
把内容拼几十遍（这是上一版测试桩自己的 bug，不是生产代码的）。

用法：python tools/test_segments.py
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


class ScriptedClient:
    '''
    按脚本逐次返回的假后端。

    脚本耗尽后**返回空文本并沿用最后的状态**，不重复最后一项。
    这一点很重要：重复最后一项会让 `done + 有文本` 无限循环。
    '''

    def __init__(self, script, ok=True):
        self.script = list(script) or [{'state': 'done', 'text': ''}]
        self.ok = ok
        self.calls = 0

    def answer_by_ts(self, ts):
        if self.calls < len(self.script):
            step = self.script[self.calls]
        else:
            # 耗尽后：空文本 + 沿用最后状态
            step = {'state': self.script[-1].get('state', 'done'), 'text': ''}
        self.calls += 1
        state = step.get('state', 'running')
        return {
            'text': step.get('text', ''),
            'state': state,
            'current': ts,
            'busy': state not in ('done', 'expired'),
            'backend': {},
            'ok': self.ok,
        }


def fail(msg):
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def run_case(name, script, expect, ok_flag=True, drain_rounds=3, max_calls=None):
    '''跑一个场景并断言结果。'''
    from core.quickask import collect_reply

    client = ScriptedClient(script, ok=ok_flag)
    chunks = []
    t0 = time.time()
    got = collect_reply(
        client,
        'ts-test',
        wait_limit=6.0,
        poll=0.01,
        on_chunk=chunks.append,
        drain_rounds=drain_rounds,
    )
    cost = time.time() - t0

    print('  [%s] 期望 %r' % (name, expect))
    print('       实际 %r（轮询 %d 次，耗时 %.2fs，回调 %d 段）'
          % (got, client.calls, cost, len(chunks)))
    if got != expect:
        fail('%s：内容不符\n        期望 %r\n        实际 %r' % (name, expect, got))
    if ''.join(chunks) != expect:
        fail('%s：on_chunk 拼起来与返回值不一致' % name)
    if max_calls is not None and client.calls > max_calls:
        fail('%s：轮询 %d 次，超过预期上限 %d' % (name, client.calls, max_calls))
    ok('%s 通过' % name)
    return client.calls


def main():
    print('=== 分段收尾测试（离线，不连真后端）===')

    # ---------------------------------------------------------------- 场景 A
    print('\n  场景 A：done 先到，最后一段晚两拍才落进缓冲（这正是丢段成因）')
    script_a = [
        {'state': 'running', 'text': '第一段'},
        {'state': 'running', 'text': '第二段'},
        {'state': 'running', 'text': '第三段'},
        {'state': 'running', 'text': '第四段'},
        {'state': 'done', 'text': ''},          # 终态先到，缓冲里还没第 5 段
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': '第五段'},     # 第 5 段这时才出现
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
    ]
    calls_a = run_case('A 迟到段', script_a, '第一段第二段第三段第四段第五段')

    # 算给用户看：旧逻辑会丢什么
    old = ''.join(s.get('text', '') for s in script_a[:5]) + script_a[5].get('text', '')
    print('       旧逻辑（终态补一次就 break）会得到：%r' % old)
    if '第五段' in old:
        fail('旧逻辑不该拿到第五段，场景设计有误')
    ok('确认真实丢段：旧逻辑丢掉「第五段」，新逻辑 %d 次轮询补全' % calls_a)

    # ---------------------------------------------------------------- 场景 B
    print('\n  场景 B：done 之后连续空（应正常收工，不白等）')
    script_b = [
        {'state': 'running', 'text': '甲'},
        {'state': 'running', 'text': '乙'},
        {'state': 'done', 'text': '丙'},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
    ]
    run_case('B 正常收尾', script_b, '甲乙丙', max_calls=8)

    # ---------------------------------------------------------------- 场景 C
    print('\n  场景 C：一段就结束')
    script_c = [
        {'state': 'done', 'text': '只有这一段'},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
    ]
    run_case('C 单段', script_c, '只有这一段', max_calls=6)

    # ---------------------------------------------------------------- 场景 D
    print('\n  场景 D：后端不可达（ok=False）必须立刻收工')
    from core.quickask import collect_reply

    client_d = ScriptedClient([{'state': 'unknown', 'text': ''}], ok=False)
    t0 = time.time()
    got_d = collect_reply(client_d, 'ts-x', wait_limit=5.0, poll=0.05)
    cost_d = time.time() - t0
    print('       实际 %r（轮询 %d 次，耗时 %.2fs）' % (got_d, client_d.calls, cost_d))
    if got_d != '':
        fail('D：不可达时应返回空串')
    if cost_d > 1.5:
        fail('D：不可达时仍在空转（%.2fs），应立即收工' % cost_d)
    ok('D 不可达立即收工（%.2fs）' % cost_d)

    # ---------------------------------------------------------------- 场景 E
    print('\n  场景 E：中途夹空段（流式输出常见）')
    script_e = [
        {'state': 'running', 'text': '一'},
        {'state': 'running', 'text': ''},
        {'state': 'running', 'text': '二'},
        {'state': 'running', 'text': ''},
        {'state': 'running', 'text': '三'},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
        {'state': 'done', 'text': ''},
    ]
    run_case('E 夹空', script_e, '一二三')

    # ---------------------------------------------------------------- 场景 F
    print('\n  场景 F：终态后**持续**返回非空（防呆硬上限必须兜住）')
    script_f = [{'state': 'done', 'text': '重复段'}] * 100
    from core.quickask import DRAIN_MAX_ROUNDS

    calls_f = run_case(
        'F 异常粘住', script_f, '重复段' * min(DRAIN_MAX_ROUNDS, 100),
        max_calls=DRAIN_MAX_ROUNDS + 2,
    )
    ok('硬上限生效：最多 %d 轮就收工（实际 %d）' % (DRAIN_MAX_ROUNDS, calls_f))

    print('\n=== 分段收尾测试全部通过 ===')
    print('  结论：终态后「连续取到空」才收工，迟到段与夹空段都不丢；')
    print('        同时有 %d 轮硬上限，后端异常时不会滚成无限拼接。' % DRAIN_MAX_ROUNDS)
    return 0


if __name__ == '__main__':
    sys.exit(main())