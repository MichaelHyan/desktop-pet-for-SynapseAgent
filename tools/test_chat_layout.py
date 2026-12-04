# -*- coding: utf-8 -*-
'''
对话窗验收：输入框可见 + 发送内容绝对干净。
================================================================
三项断言，都是这次修的问题：

  1. **布局**：建窗后输入框必须真的在窗口内（宽高 > 0，且完全落在窗口矩形内）。
     踩过的坑是「对话区先 pack + expand，把底栏挤没」。
  2. **发送内容**：拦截 client.ask，检查它收到的字符串
     与用户在输入框里敲的**逐字节相同**——不能多出任何清单或附加要求。
  3. **入口移除**：`_build_instruction` 这个注入入口必须彻底消失。

**等待策略**：`send()` 会起后台线程，`_busy` 由线程在 finally 里清。
测试如果不等就发下一条，会被「上一条还在生成」拦住（那是正常保护，
不是缺陷）。所以每轮发送前后都轮询等它回到空闲。

不连后端：用假 client，避免往用户会话发东西。

用法：python tools/test_chat_layout.py
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


class FakeClient:
    '''只记录 ask 收到了什么，不真的发请求。'''

    online = True

    def __init__(self):
        self.sent = []

    def ping(self):
        return True

    def ask(self, content):
        self.sent.append(content)
        return None  # 故意返回 None：让 worker 直接走「投递失败」分支，不轮询

    def answer_by_ts(self, ts):
        return {'text': '', 'state': 'done', 'current': '', 'busy': False, 'backend': {}, 'ok': True}


def fail(msg):
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def main():
    from core.win_layer import HAS_WIN32, enable_dpi_awareness

    enable_dpi_awareness()
    if not HAS_WIN32:
        print('非 Windows，跳过')
        return 1

    import tkinter as tk

    from core.chat import ChatWindow
    from core.config import load as load_config

    print('=== 对话窗验收 ===')
    cfg = load_config()
    client = FakeClient()

    root = tk.Tk()
    root.withdraw()

    win = ChatWindow(root, cfg, client, pet=None)
    win.show()

    def pump(seconds=0.05):
        '''推进事件循环若干秒。'''
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            time.sleep(0.01)

    def wait_idle(timeout=5.0):
        '''
        等 `_busy` 回到空闲（等后台线程收尾）。

        @param timeout: 最长等待秒数
        @returns: True = 已空闲
        '''
        end = time.time() + timeout
        while time.time() < end:
            root.update()
            if not win._busy:
                return True
            time.sleep(0.02)
        return not win._busy

    # 让 Tk 完成一轮几何计算，否则 winfo_* 全是 1
    pump(0.35)

    top = win._win
    entry = win._entry
    log = win._log
    if top is None or entry is None or log is None:
        fail('窗口控件没建起来')

    # ------------------------------------------------------------ 1) 布局
    win_w = top.winfo_width()
    win_h = top.winfo_height()
    e_y = entry.winfo_rooty() - top.winfo_rooty()
    e_h = entry.winfo_height()
    e_w = entry.winfo_width()
    log_h = log.winfo_height()

    print('  窗口 %dx%d' % (win_w, win_h))
    print('  输入框 %dx%d @ y=%d' % (e_w, e_h, e_y))
    print('  对话区高 %d' % log_h)

    if e_h <= 1 or e_w <= 1:
        fail('输入框没有实际尺寸（%dx%d）——布局仍被挤掉了' % (e_w, e_h))
    ok('输入框有实际尺寸 %dx%d' % (e_w, e_h))

    if e_y < 0 or e_y + e_h > win_h:
        fail('输入框不在窗口内：y=%d h=%d 窗口高=%d' % (e_y, e_h, win_h))
    ok('输入框完全落在窗口内（y=%d, 底边=%d ≤ %d）' % (e_y, e_y + e_h, win_h))

    if log_h < 60:
        fail('对话区太矮（%d px），几乎看不到消息' % log_h)
    ok('对话区保留了 %d px 的可读高度' % log_h)

    # ------------------------------------------------------------ 2) 发送内容
    print('\n  --- 发送内容 ---')
    samples = [
        '你好',
        '今天天气怎么样？',
        '帮我看看 D:/git 下有什么',
        ' 前后有空格  ',
        '带\n换行 的 消息',
    ]
    for sample in samples:
        if not wait_idle():
            fail('上一轮还没结束就发下一条（_busy 一直没清）')
        entry.delete(0, 'end')
        entry.insert(0, sample)
        before = len(client.sent)
        win.send()
        # 等这一轮的 ask 被调用
        deadline = time.time() + 5.0
        while time.time() < deadline and len(client.sent) == before:
            root.update()
            time.sleep(0.01)
        if len(client.sent) != before + 1:
            fail('发送后 client.ask 没有被调用一次（样本 %r）' % sample)
        got = client.sent[-1]
        want = sample.strip()  # 输入框会 strip 首尾空白
        if got != want:
            fail('发送内容被改动了！\n        输入：%r\n        实际发出：%r' % (want, got))
        print('        输入 %r → 发出 %r（多出 %d 字符）' % (want, got, len(got) - len(want)))
        wait_idle()

    ok('%d 个样本全部原样发送，零附加内容' % len(samples))

    # ------------------------------------------------------------ 3) 注入入口已移除
    import core.chat as chat_mod

    if hasattr(chat_mod, '_build_instruction'):
        fail('chat.py 里还留着 _build_instruction（清单注入的旧入口），应删除')
    ok('chat.py 里已无 _build_instruction（注入入口彻底移除）')

    win._on_close()
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
    print('\n=== 对话窗验收通过 ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())