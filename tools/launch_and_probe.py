# -*- coding: utf-8 -*-
'''
启动桌宠（独立控制台）+ 自动连通性确认。
================================================================
三件事，每件都打印可核对的证据：

  1. **不覆写提示词**：断言 `prompt.overwriteEnabled == False`，
     确保这次启动不会碰用户正在进行的会话；同时报基线是否可读
     （只组装、不发送，所以不会有任何副作用）。
  2. **独立控制台拉起**：用 CREATE_NEW_CONSOLE 起子进程，
     本脚本退出后它继续活着（桌宠不该被调用方绑死）。
  3. **连通性确认**：
       · 分层窗在（标题 `dsh-pet-<名字>`，可见、位置、尺寸）
       · 后端在线（ping）+ 工况采样（worker / pending）

用法：
    python tools/launch_and_probe.py            # 启动并确认
    python tools/launch_and_probe.py --attach   # 不启动，只测已在跑的那只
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


def enum_pet_windows():
    '''
    枚举当前所有 `dsh-pet` 相关窗口。

    @returns: {hwnd: {title, rect, w, h, visible, layered}}；无窗口时为空字典
    '''
    try:
        import win32gui
    except Exception:  # noqa: BLE001 - 非 Windows
        return {}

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
                'rect': (left, top, right, bottom),
                'w': max(0, right - left),
                'h': max(0, bottom - top),
                'visible': bool(win32gui.IsWindowVisible(hwnd)),
                'layered': bool(style & 0x00080000),
            }
        except Exception:  # noqa: BLE001
            pass
        return True

    win32gui.EnumWindows(each, None)
    return found


def pick_pet(found):
    '''
    从枚举结果里挑出真正的宠物窗（可见、标题带名字、面积最大）。

    Tk 会建一个隐藏根窗口（标题恰好是 'dsh-pet'），必须排除，
    否则会抓到那个空窗口。

    @param found: enum_pet_windows() 的返回值
    @returns: (hwnd, info) 或 (0, None)
    '''
    items = [(h, i) for h, i in found.items() if i['visible'] and i['title'] != 'dsh-pet']
    if not items:
        return 0, None
    items.sort(key=lambda kv: kv[1]['w'] * kv[1]['h'], reverse=True)
    return items[0]


def main() -> int:
    '''启动并确认。'''
    attach_only = '--attach' in sys.argv

    print('=== 启动前检查 ===')
    from core.config import load as load_config
    from core.promptkit import PromptKit

    cfg = load_config()

    # ---- 1) 断言不覆写提示词
    if cfg.prompt_overwrite_enabled:
        print('  [FAIL] prompt.overwriteEnabled = true —— 这会重置当前会话！')
        print('         请先把 config.json 的 prompt.overwriteEnabled 改成 false')
        return 1
    ok('prompt.overwriteEnabled = false（不会覆写提示词、不动你的会话）')

    # 只组装不发送：确认基线可读，但不产生任何副作用
    kit = PromptKit(cfg)
    summary = kit.summary()
    base = summary['base']
    if base['ok']:
        ok('基线与追加段可组装：%d 字（基线 %d + 追加 %d，本次启动不发送）'
           % (summary['totalChars'], base['chars'], summary['appendChars']))
        ok('基线预设 %r：%s' % (base['preset'],
                              ' + '.join('%s %d字' % (s['seg'], s['chars']) for s in base['segs'])))
    else:
        print('  [WARN] 基线不可读（预设 %r）：装入提示词时只会送追加段' % base['preset'])

    # ---- 2) 后端连通（启动前先确认）
    from core.client import BackendClient

    bcfg = cfg.plugin.get('backend') or {}
    client = BackendClient(str(bcfg.get('url') or ''), 5.0)
    backend_ok = client.ping()
    if backend_ok:
        info = client.probe()
        ok('后端在线 %s（cnm=%d worker=%s pending=%d）'
           % (client.url, info['cnm'], info['worker'], info['pending']))
    else:
        print('  [WARN] 后端连不上：碎碎念/小功能/工作状态联动会不可用，但动画与交互照常')
        print('         原因通常是端口 56700 被占用时后端会静默关闭 HTTP')

    # ---- 3) 记录启动前的窗口，用于区分新旧
    before = enum_pet_windows()
    before_hwnds = set(before.keys())
    if before_hwnds:
        h, i = pick_pet(before)
        print('  [INFO] 启动前已有 %d 个 dsh-pet 窗口（宠物窗 hwnd=%s %dx%d）'
              % (len(before_hwnds), h, (i['w'] if i else 0), (i['h'] if i else 0)))

    # ---- 4) 启动（或只测已在跑的）
    launched_pid = 0
    if attach_only:
        ok('--attach：跳过启动，直接测已在跑的那只')
        if not before_hwnds:
            return fail('没有找到已在运行的桌宠窗口')
    else:
        main_py = os.path.join(BASE_DIR, 'main.py')
        if not os.path.isfile(main_py):
            return fail('找不到 %s' % main_py)
        print('\n=== 启动（独立控制台）===')
        try:
            proc = subprocess.Popen(
                [sys.executable, main_py],
                cwd=BASE_DIR,
                creationflags=CREATE_NEW_CONSOLE,
            )
            launched_pid = proc.pid
            ok('已拉起：PID=%d（独立控制台窗口，关掉它即退出桌宠）' % launched_pid)
        except Exception as e:  # noqa: BLE001
            return fail('启动失败：%s' % e)

    # ---- 5) 等新窗口出现
    print('\n=== 等待窗口 ===')
    new_hwnd = 0
    deadline = time.time() + 20.0
    while time.time() < deadline:
        time.sleep(0.4)
        now = enum_pet_windows()
        if attach_only:
            h, _i = pick_pet(now)
            if h:
                new_hwnd = h
                break
        else:
            fresh = set(now.keys()) - before_hwnds
            if fresh:
                h, _i = pick_pet({k: now[k] for k in fresh})
                if h:
                    new_hwnd = h
                    break

    if not new_hwnd:
        return fail('20 秒内没等到宠物窗口（看那个控制台窗口里有没有报错）')

    now = enum_pet_windows()
    info = now[new_hwnd]
    left, top, _right, _bottom = info['rect']
    ok('窗口已出现：hwnd=%d title=%r %dx%d 位置=(%d,%d)'
       % (new_hwnd, info['title'], info['w'], info['h'], left, top))
    ok('可见=%s 分层=%s（分层窗口才有逐像素透明）' % (info['visible'], info['layered']))

    # ---- 6) 等首帧贴上
    print('\n=== 等待首帧 ===')
    time.sleep(2.0)
    now = enum_pet_windows()
    if new_hwnd in now and now[new_hwnd]['visible']:
        ok('窗口保持可见（首帧已贴）')
    else:
        print('  [WARN] 窗口不可见了，可能被关闭')

    # ---- 7) 工况采样：证明工作状态联动在跑
    print('\n=== 后端工况采样（每秒一次，共 4 次）===')
    for n in range(4):
        info = client.probe()
        if not info.get('ok'):
            print('  [%d] 探测失败（后端断开了？）' % n)
        else:
            busy = '忙碌' if (info['worker'] or info['pending'] > 0) else '空闲'
            print('  [%d] cnm=%d worker=%-5s pending=%d → %s'
                  % (n, info['cnm'], info['worker'], info['pending'], busy))
            if n == 0:
                if info['worker']:
                    ok('后端正在生成 → 宠物应显示「工作状态-忙碌点按」')
                elif info['pending'] > 0:
                    ok('后端有排队 → 宠物应显示「工作状态-思考冒泡」')
                else:
                    ok('后端空闲 → 宠物跑随机动画链')
        time.sleep(1.0)

    client.close()

    # ---- 8) 结论
    print('\n=== 结论 ===')
    if backend_ok:
        ok('连通性正常：后端在线，桌宠已上屏')
        print('       现在可以点它 / 拖它 / 右键试菜单')
        print('       碎碎念与小功能仍走本地兜底（未装提示词，这是预期行为）')
    else:
        print('  [INFO] 桌宠已上屏，但后端不通：动画与交互可用，联网功能暂不可用')
    if launched_pid:
        print('       关闭那个独立控制台窗口即可退出（或右键 → 退出桌宠）')
    return 0


if __name__ == '__main__':
    sys.exit(main())