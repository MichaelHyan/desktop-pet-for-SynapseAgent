# -*- coding: utf-8 -*-
'''
真实多段回复验证：确认「最后一段不再丢」。
================================================================
这是针对用户反馈「只返回四次消息」的端到端复现与修复验证。

做法：
  1. 投一条**明确要求分段**的消息，逼后端产出多段；
  2. 用修复后的 `collect_reply` 收齐，逐段记录到达时刻与内容；
  3. **边收边写结果文件**，这样即使调用方（终端）超时被杀，结果也留得住；
  4. 统计：收了几段、总字数、终态出现在第几段之后、五行是否齐全。

结果写到 `tools/_out/multiseg_result.txt`，可直接查看。

用法：
    python tools/test_multiseg_real.py          # 前台跑（会被终端超时影响）
    python tools/test_multiseg_real.py --bg      # 建议：后台跑，看结果文件
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

OUT_DIR = os.path.join(BASE_DIR, 'tools', '_out')
OUT_FILE = os.path.join(OUT_DIR, 'multiseg_result.txt')

#: 逼后端分多段：明确要求分行 + 每行有可核对的编号
TEST_MESSAGE = (
    '【多段测试3】请严格分五行回答，每行只写编号和内容，不要多余解释：\n'
    '第一行写「1-苹果」\n'
    '第二行写「2-香蕉」\n'
    '第三行写「3-橘子」\n'
    '第四行写「4-西瓜」\n'
    '第五行写「5-葡萄」'
)

_lines = []


def log(msg: str = '') -> None:
    '''
    打印并追加到结果文件（边跑边写，进程被杀也留得住）。

    @param msg: 一行文本
    '''
    print(msg)
    _lines.append(msg)
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(OUT_FILE, 'w', encoding='utf-8') as f:
            f.write('\n'.join(_lines) + '\n')
    except Exception:  # noqa: BLE001 - 写文件失败不该影响测试
        pass


def main() -> int:
    '''投递 → 收齐 → 逐段核对。'''
    from core.client import BackendClient
    from core.quickask import collect_reply

    log('=== 真实多段回复验证 ===')
    log('  测试消息：%d 字（要求分五行）' % len(TEST_MESSAGE))
    log('  开始时刻：%s' % time.strftime('%H:%M:%S'))

    client = BackendClient('http://127.0.0.1:56700/cnmd', 20.0)
    if not client.ping():
        log('  [FAIL] 后端不在线')
        return 1

    ts = client.ask(TEST_MESSAGE)
    if not ts:
        log('  [FAIL] ask 没拿到 ts')
        return 1
    log('  [OK] 已投递，ts=%s' % ts)

    segments = []
    t0 = time.time()

    def on_chunk(chunk: str) -> None:
        '''每收到一段就记下来（含到达时刻），并立即落盘。'''
        segments.append({'t': time.time() - t0, 'text': chunk})
        preview = chunk.replace('\n', ' / ')
        log('  [+%5.2fs] 第 %d 段 %3d 字 | %r'
            % (segments[-1]['t'], len(segments), len(chunk), preview[:60]))

    states = []

    def on_state(state: str) -> None:
        '''只记状态序列（去重相邻重复）。'''
        if not states or states[-1] != state:
            states.append(state)

    log('')
    log('  --- 逐段接收 ---')
    text = collect_reply(
        client,
        ts,
        wait_limit=150.0,
        poll=0.35,
        on_state=on_state,
        on_chunk=on_chunk,
    )
    cost = time.time() - t0

    log('')
    log('  --- 结果 ---')
    log('  收到的段数：%d' % len(segments))
    log('  总字数：%d' % len(text))
    log('  耗时：%.2f 秒' % cost)
    log('  状态序列：%s' % ' → '.join(states))
    log('')
    log('  完整文本：')
    for line in (text.splitlines() or ['（空）']):
        log('    | %s' % line)

    if not text.strip():
        log('')
        log('  [FAIL] 没收到任何内容')
        return 1

    expected = ['1-苹果', '2-香蕉', '3-橘子', '4-西瓜', '5-葡萄']
    found = [want for want in expected if want in text]
    missing = [want for want in expected if want not in text]

    log('')
    log('  --- 内容核对 ---')
    log('  找到 %d/%d 项：%s' % (len(found), len(expected), '、'.join(found) or '（无）'))
    if missing:
        log('  [WARN] 缺少：%s' % '、'.join(missing))
        log('         若段数>1 且最后一项缺失 → 可能丢段；若模型本身没按格式答 → 不是插件问题')
    else:
        log('  [OK] 五行全部到齐（最后一项也在，说明没丢段）')

    done_index = None
    for i, s in enumerate(states):
        if s in ('done', 'expired'):
            done_index = i
            break

    log('')
    log('  --- 收尾判定 ---')
    if done_index is None:
        log('  [INFO] 全程未进终态')
    else:
        log('  首次终态在状态序列第 %d 个（共 %d 个）' % (done_index + 1, len(states)))
    if len(segments) >= 2:
        log('  [OK] 确实是多段回复（%d 段），验证有意义' % len(segments))
    else:
        log('  [INFO] 只有 %d 段，这次后端没分段' % len(segments))

    client.close()
    log('')
    log('=== 验证结束（%s）===' % time.strftime('%H:%M:%S'))
    return 0


if __name__ == '__main__':
    sys.exit(main())