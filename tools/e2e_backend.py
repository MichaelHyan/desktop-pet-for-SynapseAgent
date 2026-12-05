# -*- coding: utf-8 -*-
'''
后端端到端测试：真的连、真的问、真的收。
================================================================
逐层验证，每层都打印原始返回，便于对照：
  1. ping                 连通性（含包装结构兼容）
  2. probe                无副作用读 backend 工况
  3. ask + answer_by_ts   完整一轮：投递 → 轮询到 done → 拼出文本
  4. Whisperer            碎碎念生成链路（含兜底）

注意：第 3、4 步会**真的往用户的 Agent 会话里发消息**，所以默认跳过，
要跑就显式加 --live：

    python tools/e2e_backend.py            # 只测 ping / probe（无副作用）
    python tools/e2e_backend.py --live     # 额外测 ask 与碎碎念（会发消息）
'''

import json
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


def fail(msg):
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def main():
    live = '--live' in sys.argv
    from core.client import BackendClient, _unwrap

    print('=== 后端端到端测试 ===')
    client = BackendClient('http://127.0.0.1:56700/cnmd', 20.0)

    # ------------------------------------------------------------ 1) 原始返回
    raw = client._post({'method': 'ping'})
    print('  [RAW]  ping → %s' % json.dumps(raw, ensure_ascii=False))
    print('  [RAW]  剥包装后 → %s' % json.dumps(_unwrap(raw), ensure_ascii=False))

    # ------------------------------------------------------------ 2) ping
    if not client.ping():
        fail('ping 判定为离线（但原始返回是成功的，说明解析仍有问题）')
    ok('ping 在线（兼容扁平与 {ok,result} 两种结构）')

    # ------------------------------------------------------------ 3) probe
    info = client.probe()
    print('  [INFO] probe → %s' % json.dumps(info, ensure_ascii=False))
    if not info.get('ok'):
        fail('probe 拿不到工况（后端对假 ts 应仍返回 backend 字段）')
    ok('probe 读到工况：cnm=%d worker=%s pending=%d msgStack=%d'
       % (info['cnm'], info['worker'], info['pending'], info['msgStack']))

    # ------------------------------------------------------------ 4) 完整一轮
    if live:
        print('  ... 向 Agent 投递测试消息（会进入用户会话）')
        ts = client.ask('（这是一条桌宠插件的连通测试消息，请只回复两个字：收到）')
        if not ts:
            fail('ask 没拿到 ts')
        ok('ask 投递成功，ts=%s' % ts)

        buf = []
        deadline = time.time() + 120.0
        last_state = None
        while time.time() < deadline:
            r = client.answer_by_ts(ts)
            if r.get('state') != last_state:
                last_state = r.get('state')
                print('  [POLL] state=%s busy=%s' % (last_state, r.get('busy')))
            chunk = r.get('text') or ''
            if chunk:
                buf.append(chunk)
            if r.get('state') in ('done', 'expired'):
                break
            time.sleep(0.3)

        text = ''.join(buf).strip()
        print('  [INFO] 收到文本：%r' % text)
        if not text:
            fail('一轮跑完但没收到任何文本')
        ok('完整一轮：投递 → 轮询 → 收到 %d 字' % len(text))

        # -------------------------------------------------------- 5) 碎碎念
        from core.whisper import Whisperer

        got = []
        # 只发触发词：怎么做由已装入的 prompt.md 规定（不再现拼长指令）
        w = Whisperer(client, '（碎碎念）')
        w.request(callback=lambda line: got.append(line))
        deadline = time.time() + 120.0
        while time.time() < deadline and not got:
            time.sleep(0.3)
        if not got:
            fail('碎碎念 120 秒内没拿到结果')
        print('  [INFO] 碎碎念：%r' % got[0])
        ok('碎碎念链路可用（%d 字）' % len(got[0]))
    else:
        print('  [SKIP] ask / 碎碎念（会往用户会话发消息，加 --live 才跑）')

    client.close()
    print('=== 端到端测试通过 ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())