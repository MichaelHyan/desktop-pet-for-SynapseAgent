# -*- coding: utf-8 -*-
'''
重启桌宠：杀掉正在跑的那只，用「不覆写提示词」的方式重新拉起。
================================================================
为什么需要它：改完源码后，已经在跑的进程读的还是旧代码（Python 启动时
就把 .py 读进内存了），改文件不会热更新。必须重启才能生效。

做法（用 pywin32 而不是 wmic，更稳）：

  1. 断言 `prompt.overwriteEnabled == false` —— 这次重启不能碰用户会话；
  2. 枚举窗口标题含 `dsh-pet` 的窗口，用 `GetWindowThreadProcessId` 拿 PID
     （排除脚本自身），`taskkill /F` 结束；
  3. 等窗口全部消失（最多 8 秒），避免新旧进程抢同一块屏幕区域；
  4. 用 CREATE_NEW_CONSOLE 重新拉起，与主程序拉起插件的方式一致；
  5. 等新窗口出现，报位置/可见/分层 + 后端工况。

用法：
    python tools/restart_pet.py
'''

import os
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

#: 创建独立控制台窗口（Windows）
CREATE_NEW_CONSOLE = 0x00000010


def fail(msg: str) -> int:
    '''打印失败并返回退出码。'''
    print('  [FAIL] %s' % msg)
    return 1


def ok(msg: str) -> None:
    '''打印通过项。'''
    print('  [OK]   %s' % msg)


def info(msg: str) -> None:
    '''打印普通信息。'''
    print('  [INFO] %s' % msg)


def enum_pet_windows():
    '''
    枚举标题含 `dsh-pet` 的窗口。

    Tk 会额外建一个隐藏根窗口（标题恰好是 `dsh-pet`），它与宠物窗同进程，
    这里一并收进来——反正按 PID 去重。

    @returns: {hwnd: {'title','w','h','visible','layered','pos'}}
    '''
    import win32gui

    found = {}

    def each(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        if 'dsh-pet' not in title:
            return True
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            style = win32gui.GetWindowLong(hwnd, -20)
            found[hwnd] = {
                'title': title,
                'w': max(0, right - left),
                'h': max(0, bottom - top),
                'pos': (left, top),
                'visible': bool(win32gui.IsWindowVisible(hwnd)),
                'layered': bool(style & 0x00080000),
            }
        except Exception:  # noqa: BLE001
            pass
        return True

    win32gui.EnumWindows(each, None)
    return found


def pet_pids() -> set:
    '''
    从宠物窗口反查进程 PID（排除本脚本自身）。

    @returns: PID 集合；没有运行中的桌宠时为空集
    '''
    import win32gui
    import win32process

    pids = set()
    self_pid = os.getpid()

    def each(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        if 'dsh-pet' not in title:
            return True
        try:
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid and pid != self_pid:
                pids.add(int(pid))
        except Exception:  # noqa: BLE001
            pass
        return True

    win32gui.EnumWindows(each, None)
    return pids


def kill_pids(pids: set) -> int:
    '''
    强制结束给定进程。

    @param pids: PID 集合
    @returns: 成功结束的个数
    '''
    killed = 0
    for pid in sorted(pids):
        try:
            proc = subprocess.run(
                ['taskkill', '/F', '/PID', str(pid)],
                capture_output=True,
                text=True,
                encoding='gbk',
                errors='replace',
                timeout=10,
            )
            if proc.returncode == 0:
                ok('已结束旧进程 PID=%d' % pid)
                killed += 1
            else:
                msg = (proc.stderr or proc.stdout or '').strip()
                print('  [WARN] 结束 PID=%d 失败：%s' % (pid, msg))
        except Exception as e:  # noqa: BLE001
            print('  [WARN] 结束 PID=%d 异常：%s' % (pid, e))
    return killed


def main() -> int:
    '''重启流程。'''
    print('=== 重启前检查 ===')
    from core.config import load as load_config

    cfg = load_config()
    if cfg.prompt_overwrite_enabled:
        print('  [FAIL] prompt.overwriteEnabled = true —— 这次重启会重置会话！')
        print('         请先把 config.json 的 prompt.overwriteEnabled 改成 false')
        return 1
    ok('prompt.overwriteEnabled = false（重启不会覆写提示词、不动你的会话）')

    # ---- 1) 找旧进程
    print('\n=== 结束旧进程 ===')
    old_windows = enum_pet_windows()
    pids = pet_pids()
    if not pids:
        info('没有运行中的桌宠（可能已经关了），直接启动新的')
    else:
        info('发现 %d 个窗口、%d 个进程：%s'
             % (len(old_windows), len(pids), '、'.join(str(p) for p in sorted(pids))))
        for hwnd, w in old_windows.items():
            if w['visible'] and w['title'] != 'dsh-pet':
                info('  可见宠物窗 hwnd=%d %r %dx%d @ %s'
                     % (hwnd, w['title'], w['w'], w['h'], w['pos']))
        kill_pids(pids)

        # 等窗口全部消失，避免新旧进程抢同一块屏幕区域
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if not enum_pet_windows():
                break
            time.sleep(0.2)
        if enum_pet_windows():
            print('  [WARN] 8 秒内仍有 dsh-pet 窗口残留（可能正在退出）')
        else:
            ok('旧窗口已全部消失')

    # ---- 2) 启动新的
    print('\n=== 启动新进程 ===')
    main_py = os.path.join(BASE_DIR, 'main.py')
    if not os.path.isfile(main_py):
        return fail('找不到 %s' % main_py)
    try:
        proc = subprocess.Popen(
            [sys.executable, main_py],
            cwd=BASE_DIR,
            creationflags=CREATE_NEW_CONSOLE,
        )
        ok('已拉起：PID=%d（独立控制台窗口，关掉它即退出桌宠）' % proc.pid)
    except Exception as e:  # noqa: BLE001
        return fail('启动失败：%s' % e)

    # ---- 3) 等新窗口
    print('\n=== 等待新窗口 ===')
    new_hwnd = 0
    new_info = None
    deadline = time.time() + 20.0
    while time.time() < deadline:
        time.sleep(0.4)
        now = enum_pet_windows()
        cands = [(h, w) for h, w in now.items() if w['visible'] and w['title'] != 'dsh-pet']
        if cands:
            cands.sort(key=lambda kv: kv[1]['w'] * kv[1]['h'], reverse=True)
            new_hwnd, new_info = cands[0]
            break

    if not new_hwnd or new_info is None:
        return fail('20 秒内没等到新宠物窗口（看那个控制台窗口里有没有报错）')

    left, top = new_info['pos']
    ok('新窗口：hwnd=%d title=%r %dx%d 位置=(%d,%d)'
       % (new_hwnd, new_info['title'], new_info['w'], new_info['h'], left, top))
    ok('可见=%s 分层=%s' % (new_info['visible'], new_info['layered']))

    # ---- 4) 等首帧
    print('\n=== 等待首帧 ===')
    time.sleep(2.0)
    now = enum_pet_windows()
    if new_hwnd in now and now[new_hwnd]['visible']:
        ok('窗口保持可见（首帧已贴）')
    else:
        print('  [WARN] 窗口不可见了，可能被关闭')

    # ---- 5) 后端连通
    print('\n=== 后端连通 ===')
    from core.client import BackendClient

    bcfg = cfg.plugin.get('backend') or {}
    client = BackendClient(str(bcfg.get('url') or ''), 5.0)
    if client.ping():
        probe = client.probe()
        ok('后端在线 %s（cnm=%d worker=%s pending=%d）'
           % (client.url, probe['cnm'], probe['worker'], probe['pending']))
        if probe['worker'] or probe['pending'] > 0:
            info('后端正忙 → 宠物应显示工作状态动画')
        else:
            info('后端空闲 → 宠物跑随机动画链')
    else:
        print('  [WARN] 后端连不上：动画与交互可用，碎碎念/小功能走本地兜底')
    client.close()

    print('\n=== 重启完成 ===')
    print('       新代码已生效（对话窗发送不再附加清单、输入框正常显示）')
    print('       提示词未覆写：你的会话没有被碰')
    return 0


if __name__ == '__main__':
    sys.exit(main())