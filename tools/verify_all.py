# -*- coding: utf-8 -*-
'''
一站式验证：自检 / 离线自检 / 提示词 / 分段收尾 / 对话窗 / 交互回归。
================================================================
每条都用子进程跑，互不影响；任一失败即整体失败。

**中文乱码的根因与解法**
  Windows 控制台默认代码页是 936（GBK）。子进程按 UTF-8 输出中文时，
  GBK 控制台会把每个汉字拆成问号。本脚本做两件事：

    1. 开跑前把控制台代码页切到 65001（UTF-8）——SetConsoleOutputCP；
    2. 给子进程显式传 PYTHONIOENCODING=utf-8，保证它吐的就是 UTF-8。

  两条都做，中文才不会被拆。若在纯管道环境（无控制台）下运行，
  第 1 步会安全失败，第 2 步仍然保证解码正确。

用法：
    python tools/verify_all.py
'''

import ctypes
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: (名字, 相对路径, 参数)
STEPS = [
    ('自检（依赖/素材/提示词/技能/触发词/后端）', 'main.py', ['--check']),
    ('离线自检（解码/合成/随机链/睡觉/菜单）', 'tools/smoke_test.py', []),
    ('提示词组装检查（只读 prompt.md）', 'tools/prompt_preview.py', ['--head', '6']),
    ('分段收尾（迟到段/夹空段/硬上限）', 'tools/test_segments.py', []),
    ('对话窗验收（输入框可见 + 发送零附加）', 'tools/test_chat_layout.py', []),
    ('交互回归（点/拖/甩/睡/菜单/兜底）', 'tests/interaction_check.py', []),
]


def _set_utf8_console() -> None:
    '''
    把 Windows 控制台代码页切到 UTF-8（65001）。

    没有控制台或非 Windows 时静默跳过——这只是让输出好看，不影响验证结果。
    '''
    if not sys.platform.startswith('win'):
        return
    try:
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:  # noqa: BLE001 - 管道 / 无控制台
        pass


def safe_print(text: str) -> None:
    '''
    打印到控制台，遇到当前编码表达不了的字符就替换掉，绝不抛异常。

    @param text: 要打印的文本
    '''
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or 'utf-8'
        print(text.encode(enc, errors='replace').decode(enc, errors='replace'))


def _child_env() -> dict:
    '''子进程环境：强制 UTF-8 输出，避免父进程按 GBK 误解码。'''
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    return env


def main() -> int:
    '''逐个跑，汇总通过 / 失败。'''
    _set_utf8_console()
    results = []
    for name, rel, args in STEPS:
        path = os.path.join(BASE_DIR, rel)
        if not os.path.isfile(path):
            results.append((name, 'MISSING', ''))
            continue
        safe_print('\n' + '=' * 60)
        safe_print('>>> %s' % name)
        safe_print('=' * 60)
        try:
            proc = subprocess.run(
                [sys.executable, path] + args,
                cwd=BASE_DIR,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=300,
                env=_child_env(),
            )
        except subprocess.TimeoutExpired:
            results.append((name, 'TIMEOUT', ''))
            continue
        out = (proc.stdout or '') + (proc.stderr or '')
        safe_print(out.rstrip())
        if proc.returncode == 0:
            results.append((name, 'PASS', ''))
        else:
            tail = '\n'.join([ln for ln in out.strip().splitlines() if ln.strip()][-6:])
            results.append((name, 'FAIL', tail))

    safe_print('\n' + '=' * 60)
    safe_print('汇总')
    safe_print('=' * 60)
    failed = 0
    for name, status, detail in results:
        safe_print('  [%-7s] %s' % (status, name))
        if status != 'PASS':
            failed += 1
            if detail:
                for ln in detail.splitlines():
                    safe_print('            %s' % ln)
    safe_print('\n结果：%s' % ('全部通过' if failed == 0 else '%d 项未通过' % failed))
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    sys.exit(main())