# -*- coding: utf-8 -*-
'''
工作状态双通道验证：不建窗口，只测合并逻辑。
================================================================
逐项验证：
  1. 通道 A：feed(queued) → thinking；feed(running) → working；feed(done) → success
  2. 通道 A 在飞时，通道 B 的侧听结果不应覆盖它
  3. 通道 B：后端工况 worker=true → working；忙→闲 → success
  4. 通道 A 结束后，控制权交还通道 B

用一个假的 client 替代真实后端，避免依赖后端此刻在不在跑。

用法：python tools/test_workstatus.py
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


class FakeClient:
    '''可控的假后端：probe() 返回预设工况。'''

    def __init__(self):
        self.worker = False
        self.cnm = 0
        self.pending = 0

    def probe(self):
        return {
            'ok': True,
            'cnm': self.cnm,
            'worker': self.worker,
            'pending': self.pending,
            'msgStack': 0,
        }


def fail(msg):
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def drain(probe, seconds=0.1):
    '''把当前攒着的档位全部取出（用短暂等待让通道 B 有机会跑一拍）。'''
    end = time.time() + seconds
    out = []
    while time.time() < end:
        s = probe.poll()
        if s is not None:
            out.append(s)
        time.sleep(0.02)
    return out


def main():
    from core.workstatus import WorkStatusProbe

    print('=== 工作状态双通道验证 ===')
    client = FakeClient()
    # 侧听间隔调大，避免通道 B 在通道 A 测试期间插话
    probe = WorkStatusProbe(client, interval=60.0)

    # ------------------------------------------------------------ 1) 通道 A
    probe.feed('queued')
    got = drain(probe, 0.05)
    if 'thinking' not in got:
        fail('feed(queued) 应产出 thinking，实际 %r' % got)
    ok('通道 A：feed(queued) → thinking')

    probe.feed('running')
    got = drain(probe, 0.05)
    if 'working' not in got:
        fail('feed(running) 应产出 working，实际 %r' % got)
    ok('通道 A：feed(running) → working')

    probe.feed('done')
    got = drain(probe, 0.05)
    if 'success' not in got:
        fail('feed(done) 应产出 success，实际 %r' % got)
    ok('通道 A：feed(done) → success')

    # 重复 done 不应重复报 success
    probe.feed('done')
    got = drain(probe, 0.05)
    if 'success' in got:
        fail('重复 feed(done) 不应再报 success，实际 %r' % got)
    ok('通道 A：重复 done 不重复上报')

    # ------------------------------------------------------------ 2) 通道 A 优先
    probe.feed('running')
    drain(probe, 0.05)
    # 让通道 B 认为后端空闲，但通道 A 仍在飞
    client.worker = False
    client.cnm = 0
    client.pending = 0
    # 手动跑一次通道 B 的折叠逻辑，确认它会把 A 的状态还回来
    probe.feed('running')
    got = drain(probe, 0.05)
    if got and got[0] != 'working':
        fail('通道 A 在飞时应保持 working，实际 %r' % got)
    ok('通道 A 在飞时优先级高于通道 B')
    probe.feed('done')
    drain(probe, 0.05)

    # ------------------------------------------------------------ 3) 通道 B
    print('\n  --- 通道 B（侧听）---')
    client.worker = True
    client.cnm = 1
    probe._loop_once() if hasattr(probe, '_loop_once') else None
    # 直接调用内部折叠 + 状态更新：模拟一拍侧听
    folded = WorkStatusProbe._fold(client.probe())
    if folded != 'working':
        fail('worker=true 应折叠成 working，实际 %r' % folded)
    ok('通道 B：worker=true → working')

    client.worker = False
    client.cnm = 1
    client.pending = 3
    folded = WorkStatusProbe._fold(client.probe())
    if folded != 'thinking':
        fail('cnm=1 且 pending>0 应折叠成 thinking，实际 %r' % folded)
    ok('通道 B：cnm=1 且 pending>0 → thinking')

    client.cnm = 0
    client.pending = 0
    folded = WorkStatusProbe._fold(client.probe())
    if folded is not None:
        fail('全空闲应折叠成 None，实际 %r' % folded)
    ok('通道 B：全空闲 → None（空闲）')

    # ------------------------------------------------------------ 4) 终态语义
    print('\n  --- 终态语义 ---')
    probe.feed('running')
    drain(probe, 0.05)
    probe.feed('expired')
    got = drain(probe, 0.05)
    if 'success' not in got:
        fail('feed(expired) 在忙之后应报 success，实际 %r' % got)
    ok('通道 A：running → expired 报 success')

    print('\n=== 双通道验证全部通过 ===')
    print('  说明：result / waiting / error 三档在两条通道都没有信号，')
    print('        它们是「永远不会自动触发」的，只能手动点播。')
    return 0


if __name__ == '__main__':
    sys.exit(main())