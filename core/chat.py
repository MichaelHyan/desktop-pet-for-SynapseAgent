# -*- coding: utf-8 -*-
'''
对话窗：把桌宠当聊天对象。
================================================================
后端只有 `ask` + `answer_by_ts`，所以这里做三件事：

  1. **发消息**：ask 拿 ts，后台线程按 ts 轮询，把该世代的段落拼起来。
  2. **动作联动**：模型输出 `[[anim:动画名]]` 时让宠物当场演一遍。
  3. **配图联动**：模型输出 `[[meme:名称]]` 时弹带图气泡。

**用户输入必须绝对干净（重要）**
  早期实现会在「提示词未装」时把动作/配图清单拼到用户消息尾部，
  结果是主人发一句「你好」，后端收到的却是「你好 + 一大段清单」——
  既污染了真实输入，又每条消息白烧上千 token。

  现在**一律原样发送**：`send()` 里 `message = text`，一个字符都不加。
  清单只属于系统提示词——`prompt.md` 的 `{{ACTIONS}}` / `{{MEMES}}` 占位符
  在「装入提示词」时一次性展开。

**收尾必须取到空（和 quickask 共用同一套逻辑）**
  早期这里是「终态后再取一次就 break」，导致后端分 5 段时只显示 4 段。
  现在直接复用 `quickask.collect_reply`：终态后连续取到空才收工，
  并且通过 `on_chunk` 流式上屏——两处行为永远一致，不会各自漂移。

与上游的差异（写进 docs）：
  * 上游用结构化输出让模型选动作与图片；后端没有结构化通道，只能用文本标记。
  * 模型选择无法按请求指定：后端只有当前模型的全局设置。
  * 历史轮数由后端自己管，本插件不截断、也不上传历史。
'''

from __future__ import annotations

import re
import threading
import time
import tkinter as tk
from tkinter import scrolledtext
from typing import Any, Dict, Optional

from . import menu as menu_mod
from .client import BackendClient
from .config import PetConfig
from .quickask import collect_reply

#: 动作标记：[[anim:动画名]]
_ANIM_RE = re.compile(r'\[\[\s*anim\s*:\s*([^\]\n]+?)\s*\]\]', re.IGNORECASE)
#: 配图标记：[[meme:名称]]
_MEME_RE = re.compile(r'\[\[\s*meme\s*:\s*([^\]\n]+?)\s*\]\]', re.IGNORECASE)

#: 等待回复的最长时间（秒）
_REPLY_TIMEOUT = 180.0
#: 未到终态时的轮询间隔（秒）
_POLL_SEC = 0.35

#: 窗口尺寸（逻辑像素）：高度要能让「顶栏 + 至少四行对话 + 底栏」同时放下
_WIN_W = 470
_WIN_H = 620
_WIN_MIN_W = 380
_WIN_MIN_H = 360

_singleton: Optional['ChatWindow'] = None


def _split_marks(text: str) -> Dict[str, Any]:
    '''
    拆出动作 / 配图标记。

    标记被**移出**正文：它们是指令，不该显示给用户。
    模型没输出标记时两个字段都是 None。

    @param text: 模型输出的一段文本
    @returns: {text: 干净正文, anim: 动作名或 None, meme: 配图名或 None}
    '''
    anim: Optional[str] = None
    meme: Optional[str] = None
    m = _ANIM_RE.search(text or '')
    if m:
        anim = m.group(1).strip()
    m = _MEME_RE.search(text or '')
    if m:
        meme = m.group(1).strip()
    clean = _ANIM_RE.sub('', text or '')
    clean = _MEME_RE.sub('', clean).strip()
    return {'text': clean, 'anim': anim, 'meme': meme}


class ChatWindow:
    '''
    对话窗。

    `pet` 可选：给了就能驱动宠物演动作 / 弹配图，也能查提示词是否已装。
    '''

    def __init__(self, root: tk.Tk, cfg: PetConfig, client: BackendClient, pet: Optional[Any] = None) -> None:
        self.root = root
        self.cfg = cfg
        self.client = client
        self.pet = pet
        self._win: Optional[tk.Toplevel] = None
        self._log: Optional[scrolledtext.ScrolledText] = None
        self._entry: Optional[tk.Entry] = None
        self._send_btn: Optional[tk.Button] = None
        self._status: Optional[tk.Label] = None
        self._hint: Optional[tk.Label] = None
        self._busy = False
        self._stop = threading.Event()

    # ------------------------------------------------------------------ 提示词状态
    def _prompt_applied(self) -> bool:
        '''
        统一提示词是否已装进后端。

        只影响「给主人看的提示文案」——发送内容与它无关，永远是原话。
        '''
        if self.pet is None:
            return False
        try:
            return bool(self.pet.prompt_applied())
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ 构建
    def show(self) -> None:
        '''显示（已存在则提到前台）。'''
        if self._win is not None and self._win.winfo_exists():
            self._win.deiconify()
            self._win.lift()
            self._win.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title('与 %s 对话' % self.cfg.name)
        win.geometry('%dx%d' % (_WIN_W, _WIN_H))
        win.minsize(_WIN_MIN_W, _WIN_MIN_H)
        win.protocol('WM_DELETE_WINDOW', self._on_close)
        win.configure(bg='#1e1f22')

        # ============================================================
        # 布局顺序很关键（踩过的坑）：
        #   pack 是按调用顺序分配空间的。如果先 pack 了 expand=True 的对话区，
        #   它会把整个窗口吃满，后面 pack 的底栏就一点位置都不剩——表现正是
        #   「看不见输入框」。
        #   正确顺序：顶栏(side=top) → 底栏(side=bottom) → 对话区(最后，吃剩余)。
        # ============================================================

        # ---- 1) 顶栏
        header = tk.Frame(win, bg='#2b2d31', height=46)
        header.pack(fill='x', side='top')
        header.pack_propagate(False)
        tk.Label(
            header,
            text=self.cfg.name,
            bg='#2b2d31',
            fg='#e8e8e8',
            font=('Microsoft YaHei UI', 11, 'bold'),
        ).pack(side='left', padx=(14, 8))
        self._status = tk.Label(
            header,
            text='在线' if self.client.online else '检测中…',
            bg='#2b2d31',
            fg='#8a90a0',
            font=('Microsoft YaHei UI', 9),
        )
        self._status.pack(side='left')
        self._hint = tk.Label(
            header,
            text='',
            bg='#2b2d31',
            fg='#6f7684',
            font=('Microsoft YaHei UI', 9),
        )
        self._hint.pack(side='right', padx=(0, 14))

        # ---- 2) 底栏（先于对话区 pack，保证永远可见）
        bottom = tk.Frame(win, bg='#26282c')
        bottom.pack(fill='x', side='bottom')
        tk.Frame(bottom, bg='#3a3d42', height=1).pack(fill='x', side='top')

        row = tk.Frame(bottom, bg='#26282c')
        row.pack(fill='x', padx=10, pady=9)

        self._entry = tk.Entry(
            row,
            font=('Microsoft YaHei UI', 10),
            bg='#313338',
            fg='#e8e8e8',
            insertbackground='#e8e8e8',
            relief='flat',
            bd=0,
        )
        self._entry.pack(side='left', fill='x', expand=True, ipady=7)
        self._entry.bind('<Return>', lambda _e: self.send())

        self._send_btn = tk.Button(
            row,
            text='发送',
            command=self.send,
            bg='#3b82f6',
            fg='#ffffff',
            activebackground='#2f6fd0',
            activeforeground='#ffffff',
            relief='flat',
            bd=0,
            cursor='hand2',
            font=('Microsoft YaHei UI', 10),
            padx=16,
        )
        self._send_btn.pack(side='left', padx=(8, 0), ipady=4)

        # ---- 3) 对话区（最后 pack，吃掉剩下的全部高度）
        self._log = scrolledtext.ScrolledText(
            win,
            wrap='word',
            bg='#1e1f22',
            fg='#e8e8e8',
            insertbackground='#e8e8e8',
            font=('Microsoft YaHei UI', 10),
            bd=0,
            padx=12,
            pady=10,
            state='disabled',
        )
        self._log.pack(fill='both', expand=True, side='top')

        self._win = win
        self._append('系统', '直接输入说话即可。', '#8a90a0')
        self._update_hint()
        self._entry.focus_set()
        self._refresh_online()

    def _update_hint(self) -> None:
        '''右上角那行小字：只为告知标记联动是否就绪，不参与发送。'''
        if self._hint is None or not self._hint.winfo_exists():
            return
        applied = self._prompt_applied()
        text = '标记联动就绪' if applied else '未装提示词（不会演动作/配图）'
        color = '#6f9a72' if applied else '#8a7a5a'
        try:
            self._hint.configure(text=text, fg=color)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_online(self) -> None:
        '''后台判一次在线状态，避免打开窗口就先卡 15 秒。'''

        def probe() -> None:
            ok = self.client.ping()

            def apply() -> None:
                if self._status is not None and self._status.winfo_exists():
                    self._status.configure(text='在线' if ok else '未连接（后端网络服务未开？）')
                self._update_hint()

            try:
                self.root.after(0, apply)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=probe, daemon=True).start()

    # ------------------------------------------------------------------ 输出
    def _append(self, who: str, text: str, color: str = '#e8e8e8') -> None:
        '''往对话区追加一段。'''
        log = self._log
        if log is None or not log.winfo_exists():
            return
        log.configure(state='normal')
        log.insert('end', '\n' + who + '：', (who,))
        log.insert('end', text + '\n')
        log.tag_configure('你', foreground='#7cb7ff')
        log.tag_configure('宠物', foreground='#9ee493')
        log.tag_configure('系统', foreground='#8a90a0')
        log.configure(state='disabled')
        log.see('end')

    # ------------------------------------------------------------------ 发送
    def send(self) -> None:
        '''
        发送当前输入框内容。

        **用户原话一个字都不加**：动作/配图清单属于系统提示词，
        不随消息注入（那样既污染真实输入，又每条消息白烧上千 token）。
        '''
        entry = self._entry
        if entry is None or not entry.winfo_exists():
            return
        text = entry.get().strip()
        if not text:
            return
        entry.delete(0, 'end')
        self._append('你', text)
        if self._busy:
            self._append('系统', '上一条还在生成，先等它说完～')
            return

        # ← 关键：原样发送
        message = text

        self._busy = True
        if self._send_btn is not None and self._send_btn.winfo_exists():
            self._send_btn.configure(state='disabled', text='生成中')
        threading.Thread(target=self._worker, args=(message,), daemon=True).start()

    def _worker(self, message: str) -> None:
        '''
        投递 → 轮询该世代 → 上屏。

        收尾复用 `quickask.collect_reply`（终态后连续取到空才收工），
        与碎碎念 / 小功能走同一套逻辑，避免两处行为漂移。
        '''
        try:
            ts = self.client.ask(message)
            if not ts:
                self._ui_append('系统', '投递失败：后端没回时间戳（网络服务未开？端口被占用时后端会静默关掉 HTTP）')
                return
            collected = collect_reply(
                self.client,
                ts,
                wait_limit=_REPLY_TIMEOUT,
                poll=_POLL_SEC,
                on_chunk=self._consume,
            )
            if not collected:
                self._ui_append('系统', '这一轮没有拿到回复（可能超时或被暂停）。')
        except Exception as e:  # noqa: BLE001
            self._ui_append('系统', '出错：%s' % e)
        finally:
            self._busy = False
            self._ui_busy_done()

    def _consume(self, chunk: str) -> None:
        '''处理一段输出：拆标记、上屏正文、驱动动作与配图。'''
        marks = _split_marks(chunk)
        if marks['text']:
            self._ui_append('宠物', marks['text'])
        if marks['anim']:
            self._ui_apply_anim(marks['anim'])
        if marks['meme']:
            self._ui_apply_meme(marks['meme'])

    # ------------------------------------------------------------------ UI 回调
    def _ui_append(self, who: str, text: str) -> None:
        try:
            self.root.after(0, lambda: self._append(who, text))
        except Exception:  # noqa: BLE001
            pass

    def _ui_anim(self, name: str) -> None:
        def run() -> None:
            self._append('系统', '（演了一段：%s）' % name)

        try:
            self.root.after(0, run)
        except Exception:  # noqa: BLE001
            pass

    def _ui_apply_anim(self, name: str) -> None:
        '''让宠物演一段（名字必须在该条目的可点播集合里）。'''
        valid = menu_mod.all_animation_names(self.cfg.animations)
        if name not in valid:
            return
        if self.pet is not None:
            try:
                self.root.after(0, lambda: self.pet.play_external(name, True))
            except Exception:  # noqa: BLE001
                pass
        self._ui_anim(name)

    def _ui_apply_meme(self, name: str) -> None:
        '''让宠物弹一张表情包。'''
        path = self.cfg.meme_path(name)
        if not path:
            return
        if self.pet is not None:
            try:
                self.root.after(0, lambda: self.pet.show_text(self.cfg.memes.get(name, name), path))
            except Exception:  # noqa: BLE001
                pass

    def _ui_busy_done(self) -> None:
        def done() -> None:
            if self._send_btn is not None and self._send_btn.winfo_exists():
                self._send_btn.configure(state='normal', text='发送')

        try:
            self.root.after(0, done)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 关闭
    def _on_close(self) -> None:
        global _singleton
        self._stop.set()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._win = None
            self._log = None
            self._entry = None
            self._send_btn = None
            self._status = None
            self._hint = None
        _singleton = None


def open_chat(root: tk.Tk, cfg: PetConfig, client: BackendClient, pet: Optional[Any] = None) -> ChatWindow:
    '''
    打开（或复用）对话窗。

    @param pet: 桌宠实例；给了就能驱动动作与配图，也能查提示词是否已装
    @returns: 对话窗对象
    '''
    global _singleton
    if _singleton is not None and _singleton._win is not None and _singleton._win.winfo_exists():
        _singleton.show()
        return _singleton
    win = ChatWindow(root, cfg, client, pet=pet)
    _singleton = win
    win.show()
    return win