# -*- coding: utf-8 -*-
'''
气泡窗口：碎碎念 / 工作状态 / 对话提示的显示载体。
================================================================
用 tkinter 的 Toplevel 做，`overrideredirect` 去掉标题栏，
再用 `-transparentcolor` 把画布底色抠掉，得到圆角矩形的浮层。

为什么不用分层窗口：气泡内容是**动态文字 + 可选配图**，tkinter 的字体测量、
换行、图片缩放都是现成的；每帧重画一次文字再走 UpdateLayeredWindow
既复杂又慢。桌面宠物本体才需要逐像素 alpha，气泡用透明色抠图足够。
'''

from __future__ import annotations

import os
import sys
import tkinter as tk
import tkinter.font as tkfont
from typing import List, Optional, Tuple

from PIL import Image, ImageTk

IS_WIN = sys.platform.startswith('win')

#: 被抠掉的背景色（选一个不会出现在文字与图片里的纯色）
CHROMA = '#010203'

#: 已注册的字体文件，避免重复 AddFontResourceEx
_registered_fonts: List[str] = []


def register_font(path: str) -> Optional[str]:
    '''
    把 ttf/otf 注册到当前进程，返回猜测的字体族名。

    只对 Windows 生效（其余平台返回 None，调用方回落系统字体）。
    族名取自文件名——中文 ttf 通常族名 = 文件名；猜错只是回落默认字体，不影响功能。
    '''
    if not path or not os.path.isfile(path) or not IS_WIN:
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    if path in _registered_fonts:
        return stem
    try:
        import ctypes

        FR_PRIVATE = 0x10
        n = ctypes.windll.gdi32.AddFontResourceExW(path, FR_PRIVATE, 0)
        if not n:
            return None
        _registered_fonts.append(path)
        return stem
    except Exception:  # noqa: BLE001
        return None


class Bubble:
    '''
    一个可复用的气泡浮层。

    同一时刻只显示一个气泡；再次 show() 会覆盖内容并重置计时。
    '''

    def __init__(
        self,
        master: tk.Misc,
        font_family: str = 'Microsoft YaHei UI',
        font_size: int = 13,
        max_width: int = 320,
        text_color: str = '#2b2b2b',
        bg_color: str = '#ffffff',
        border_color: str = '#d8dde6',
    ) -> None:
        self.master = master
        self.font_family = font_family
        self.font_size = int(font_size)
        self.max_width = int(max_width)
        self.text_color = text_color
        self.bg_color = bg_color
        self.border_color = border_color

        self._top: Optional[tk.Toplevel] = None
        self._canvas: Optional[tk.Canvas] = None
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._hide_job: Optional[str] = None
        self._font: Optional[tkfont.Font] = None

    # ------------------------------------------------------------------ 字体
    def _get_font(self) -> tkfont.Font:
        '''惰性创建字体对象（要等 Tk 起来后才能创建）。'''
        if self._font is None:
            try:
                self._font = tkfont.Font(family=self.font_family, size=self.font_size)
            except Exception:  # noqa: BLE001 - 字体族不存在时回落系统默认
                self._font = tkfont.Font(size=self.font_size)
        return self._font

    # ------------------------------------------------------------------ 折行
    def _wrap(self, text: str) -> List[str]:
        '''按像素宽度折行：逐字累加测量，遇到换行符强制断行。'''
        font = self._get_font()
        limit = self.max_width - 28
        lines: List[str] = []
        for para in str(text or '').split('\n'):
            if not para:
                lines.append('')
                continue
            cur = ''
            for ch in para:
                trial = cur + ch
                if font.measure(trial) > limit and cur:
                    lines.append(cur)
                    cur = ch
                else:
                    cur = trial
            if cur:
                lines.append(cur)
        return lines or ['']

    # ------------------------------------------------------------------ 尺寸
    def _layout(
        self, text: str, image_path: Optional[str]
    ) -> Tuple[int, int, List[str], Optional[Image.Image]]:
        '''算气泡尺寸与配图。'''
        lines = self._wrap(text)
        font = self._get_font()
        line_h = font.metrics('linespace')
        text_w = max((font.measure(ln) for ln in lines), default=0)

        img = None
        img_w = 0
        img_h = 0
        if image_path and os.path.isfile(image_path):
            try:
                src = Image.open(image_path).convert('RGBA')
                target_w = min(180, max(80, text_w or 140))
                ratio = target_w / float(src.width or 1)
                src = src.resize(
                    (max(1, int(src.width * ratio)), max(1, int(src.height * ratio))),
                    Image.LANCZOS,
                )
                img = src
                img_w, img_h = src.size
            except Exception:  # noqa: BLE001 - 配图失败不影响文字
                img = None

        pad_x, pad_y = 14, 10
        gap = 8 if (img is not None and lines) else 0
        content_w = max(text_w, img_w)
        width = max(60, content_w + pad_x * 2)
        height = pad_y * 2 + len(lines) * line_h + (img_h + gap if img is not None else 0)
        return width, height, lines, img

    # ------------------------------------------------------------------ 显示
    def show(
        self,
        text: str,
        image_path: Optional[str] = None,
        anchor: Optional[Tuple[int, int, int, int]] = None,
        duration: float = 10.0,
    ) -> None:
        '''
        显示一句话（可带配图）。

        @param text: 正文
        @param image_path: 配图绝对路径（表情包），None = 纯文字
        @param anchor: 宠物窗口的 (x, y, w, h)；气泡会贴在其上方居中
        @param duration: 显示时长（秒），<= 0 表示不自动隐藏
        '''
        if not str(text or '').strip() and not image_path:
            return
        width, height, lines, img = self._layout(text, image_path)
        self._ensure_window()
        top, canvas = self._top, self._canvas
        if top is None or canvas is None:
            return
        canvas.delete('all')
        top.geometry('%dx%d' % (width, height))
        canvas.configure(width=width, height=height)

        r = 12
        self._round_rect(canvas, 1, 1, width - 2, height - 2, r, self.bg_color, self.border_color)

        y = 10
        if img is not None:
            self._photo = ImageTk.PhotoImage(img)
            canvas.create_image(width // 2, y, image=self._photo, anchor='n')
            y += img.height + (8 if lines else 0)
        font = self._get_font()
        line_h = font.metrics('linespace')
        for ln in lines:
            canvas.create_text(width // 2, y, text=ln, font=font, fill=self.text_color, anchor='n')
            y += line_h

        self._place(anchor, width, height)
        top.deiconify()
        top.lift()
        if self._hide_job is not None:
            try:
                self.master.after_cancel(self._hide_job)
            except Exception:  # noqa: BLE001
                pass
            self._hide_job = None
        if duration and duration > 0:
            self._hide_job = self.master.after(int(duration * 1000), self.hide)

    def _place(self, anchor: Optional[Tuple[int, int, int, int]], width: int, height: int) -> None:
        '''把气泡摆到宠物正上方；越界则翻到下方 / 夹进屏幕。'''
        top = self._top
        if top is None:
            return
        screen_w = self.master.winfo_screenwidth()
        screen_h = self.master.winfo_screenheight()
        if anchor is None:
            x = (screen_w - width) // 2
            y = (screen_h - height) // 2
        else:
            ax, ay, aw, ah = anchor
            x = ax + aw // 2 - width // 2
            y = ay - height - 12
            if y < 8:
                y = ay + ah + 12
            x = max(8, min(x, screen_w - width - 8))
            y = max(8, min(y, screen_h - height - 8))
        top.geometry('+%d+%d' % (x, y))

    # ------------------------------------------------------------------ 构建
    def _ensure_window(self) -> None:
        '''惰性创建 Toplevel 与画布。'''
        if self._top is not None and self._top.winfo_exists():
            return
        top = tk.Toplevel(self.master)
        top.overrideredirect(True)
        try:
            top.attributes('-topmost', True)
        except Exception:  # noqa: BLE001
            pass
        top.configure(bg=CHROMA)
        if IS_WIN:
            try:
                top.attributes('-transparentcolor', CHROMA)
            except Exception:  # noqa: BLE001 - 非 Windows 或 Tk 版本不支持
                pass
        canvas = tk.Canvas(top, bg=CHROMA, highlightthickness=0, bd=0)
        canvas.pack(fill='both', expand=True)
        top.withdraw()
        self._top = top
        self._canvas = canvas

    def _round_rect(
        self,
        canvas: tk.Canvas,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        r: int,
        fill: str,
        outline: str,
    ) -> None:
        '''在画布上画一个圆角矩形（四角圆弧 + 两块矩形 + 四条边线）。'''
        canvas.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r, start=90, extent=90, fill=fill, outline=fill)
        canvas.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r, start=0, extent=90, fill=fill, outline=fill)
        canvas.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2, start=180, extent=90, fill=fill, outline=fill)
        canvas.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2, start=270, extent=90, fill=fill, outline=fill)
        canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline=fill)
        canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline=fill)
        canvas.create_line(x1 + r, y1, x2 - r, y1, fill=outline)
        canvas.create_line(x1 + r, y2, x2 - r, y2, fill=outline)
        canvas.create_line(x1, y1 + r, x1, y2 - r, fill=outline)
        canvas.create_line(x2, y1 + r, x2, y2 - r, fill=outline)

    # ------------------------------------------------------------------ 隐藏
    def hide(self) -> None:
        '''隐藏气泡。'''
        self._hide_job = None
        if self._top is not None and self._top.winfo_exists():
            self._top.withdraw()

    def is_visible(self) -> bool:
        '''气泡是否正在显示。'''
        if self._top is None or not self._top.winfo_exists():
            return False
        try:
            return self._top.state() == 'normal'
        except Exception:  # noqa: BLE001
            return False

    def destroy(self) -> None:
        '''销毁气泡窗口。'''
        if self._top is not None:
            try:
                self._top.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._top = None
            self._canvas = None