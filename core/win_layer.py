# -*- coding: utf-8 -*-
'''
Win32 分层窗口（逐像素 alpha）
================================================================
dsh-pet 靠 Electron 透明窗 + `<video>` 播 VP9-alpha 的 webm。本插件是纯 Python
进程，没有浏览器，所以自己实现等价能力：

  * 用 WS_EX_LAYERED 窗口 + UpdateLayeredWindow 上传 32 位 BGRA 位图，
    真正逐像素 alpha（不是 tkinter 的透明色抠图，边缘不会锯齿/白边）。
  * 分层窗口的命中测试按 alpha 走：透明处自动穿透点击，人物身上才收得到
    鼠标消息——正好等价于桌宠「点得到人、点不到空气」。
  * 窗口用 WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW：不抢焦点、不进任务栏。

**位图必须是 DIB Section，不能用 CreateCompatibleBitmap**：
  * `CreateCompatibleBitmap` 建的是 DDB（设备相关位图），它的位深由屏幕 DC
    决定，`SetBitmapBits` 写入时会被驱动转换，alpha 通道不保证存活，
    表现在屏幕上就是「透明边缘发黑 / 整块不透明」。
  * `CreateDIBSection` 建的才是真正可寻址的 32bpp 位图，`ppvBits` 直接给出
    像素内存地址，memmove 进去的每个字节（含 alpha）都原样生效。
  pywin32 的 `PyCBitmap` 没有暴露 CreateDIBSection，所以这一段走 ctypes。

其他硬性要求：
  * 位图必须**预乘 alpha**（channel = c*a/255），否则半透明边缘会发黑。
  * 每次上传都要同时给 position 与 size。

窗口本身仍由 win32gui 创建（WNDCLASS + CreateWindowEx），这样窗口过程能
直接收到 Python 回调。
'''

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable, Dict, Optional, Tuple

import numpy as np
from PIL import Image

try:
    import win32api
    import win32con
    import win32gui

    HAS_WIN32 = True
except Exception as e:  # pragma: no cover - 非 Windows 或没装 pywin32
    win32api = win32con = win32gui = None
    HAS_WIN32 = False
    print('[dsh-pet] pywin32 不可用，无法创建分层窗口: %s' % e)

_CLASS_NAME = 'DshPetLayeredWindow'
_class_registered = False
_wndproc_ref = None
_instances: Dict[int, 'LayeredWindow'] = {}

#: 鼠标消息回调：on_mouse(event, x, y)，坐标为屏幕像素
MouseHandler = Callable[[str, int, int], None]

# ---------------------------------------------------------------- Win32 常量
BI_RGB = 0
DIB_RGB_COLORS = 0
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
ULW_ALPHA = 0x00000002
SPI_GETWORKAREA = 0x0030
PM_REMOVE = 0x0001

#: 消息号 → 事件名
_MOUSE_MAP: Dict[int, str] = {}
if HAS_WIN32:
    _MOUSE_MAP = {
        win32con.WM_LBUTTONDOWN: 'down',
        win32con.WM_LBUTTONUP: 'up',
        win32con.WM_RBUTTONUP: 'right',
        win32con.WM_MOUSEMOVE: 'move',
        win32con.WM_LBUTTONDBLCLK: 'double',
    }


# ---------------------------------------------------------------- ctypes 结构
class _POINT(ctypes.Structure):
    '''Win32 POINT。'''

    _fields_ = [('x', wintypes.LONG), ('y', wintypes.LONG)]


class _SIZE(ctypes.Structure):
    '''Win32 SIZE。'''

    _fields_ = [('cx', wintypes.LONG), ('cy', wintypes.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    '''Win32 BLENDFUNCTION（ULW_ALPHA 的混合参数）。'''

    _fields_ = [
        ('BlendOp', wintypes.BYTE),
        ('BlendFlags', wintypes.BYTE),
        ('SourceConstantAlpha', wintypes.BYTE),
        ('AlphaFormat', wintypes.BYTE),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    '''Win32 BITMAPINFOHEADER。'''

    _fields_ = [
        ('biSize', wintypes.DWORD),
        ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    '''Win32 BITMAPINFO（调色板留三位够用：32bpp 不需要调色板）。'''

    _fields_ = [('bmiHeader', _BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


class _RECT(ctypes.Structure):
    '''Win32 RECT。'''

    _fields_ = [
        ('left', wintypes.LONG),
        ('top', wintypes.LONG),
        ('right', wintypes.LONG),
        ('bottom', wintypes.LONG),
    ]


_gdi32 = ctypes.WinDLL('gdi32', use_last_error=True) if HAS_WIN32 else None
_user32 = ctypes.WinDLL('user32', use_last_error=True) if HAS_WIN32 else None

if HAS_WIN32:
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        ctypes.POINTER(_SIZE),
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION),
        wintypes.DWORD,
    ]
    _user32.UpdateLayeredWindow.restype = wintypes.BOOL
    _user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    _user32.SystemParametersInfoW.restype = wintypes.BOOL
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.PeekMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t


def _ensure_class() -> None:
    '''注册窗口类（只需一次，且必须保持 wndproc 引用防止被 GC）。'''
    global _class_registered, _wndproc_ref
    if _class_registered or not HAS_WIN32:
        return

    def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int):
        inst = _instances.get(hwnd)
        if inst is not None:
            try:
                if inst._on_message(msg, wparam, lparam):
                    return 0
            except Exception:  # noqa: BLE001 - 消息处理异常不该炸掉窗口过程
                pass
        if msg == win32con.WM_DESTROY:
            _instances.pop(hwnd, None)
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    _wndproc_ref = _wndproc
    wc = win32gui.WNDCLASS()
    wc.lpszClassName = _CLASS_NAME
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.lpfnWndProc = _wndproc
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    # 背景刷必须留空（0）：分层窗口的像素全由 UpdateLayeredWindow 提供，
    # 系统不需要擦背景。pywin32 的 hbrBackground 只接受整数句柄，赋 None 会抛 TypeError。
    wc.hbrBackground = 0
    try:
        win32gui.RegisterClass(wc)
    except Exception:  # noqa: BLE001 - 已注册（同进程重复注册 / 上次没退干净）
        pass
    _class_registered = True


def premultiply_bgra(img: Image.Image) -> bytes:
    '''
    PIL RGBA 图 → 预乘 alpha 的 BGRA 字节串（UpdateLayeredWindow 的入参）。

    用 numpy 向量化，462x260 一帧约 1ms；纯 Python 循环会慢两个数量级。
    '''
    if img.mode != 'RGBA':
        img = img.convert('RGBA')
    arr = np.asarray(img, dtype=np.uint16)
    a = arr[:, :, 3]
    rgb = (arr[:, :, :3] * a[:, :, None] // 255).astype(np.uint8)
    h, w = a.shape
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[:, :, 0] = rgb[:, :, 2]  # B
    out[:, :, 1] = rgb[:, :, 1]  # G
    out[:, :, 2] = rgb[:, :, 0]  # R
    out[:, :, 3] = a.astype(np.uint8)
    return out.tobytes()


class LayeredWindow:
    '''
    一块逐像素透明的窗口。

    用法：构造 → set_image() 反复贴帧 → move() 改位置 → pump() 抽消息 → destroy()。
    位置语义对调用方统一为「窗口左上角的屏幕像素坐标」。
    '''

    def __init__(
        self,
        width: int,
        height: int,
        title: str = 'dsh-pet',
        topmost: bool = True,
        on_mouse: Optional[MouseHandler] = None,
    ) -> None:
        if not HAS_WIN32:
            raise RuntimeError('pywin32 不可用，无法创建分层窗口')
        _ensure_class()
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.title = title
        self.topmost = bool(topmost)
        self.on_mouse = on_mouse
        self.hwnd = 0
        self.x = 0
        self.y = 0
        self.visible = False
        self._destroyed = False

        # GDI 资源（全部由 ctypes 管理）
        self._screen_dc = _user32.GetDC(0)
        self._mem_dc = _gdi32.CreateCompatibleDC(self._screen_dc)
        self._hbitmap = 0
        self._old_bitmap = 0
        self._bits = ctypes.c_void_p(0)
        self._bytes_per_row = self.width * 4

        self._create_window()
        self._create_dib()

    # ------------------------------------------------------------------ 创建
    def _create_window(self) -> None:
        '''建分层窗口（不激活、不进任务栏）。'''
        ex = win32con.WS_EX_LAYERED | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
        if self.topmost:
            ex |= win32con.WS_EX_TOPMOST
        self.hwnd = win32gui.CreateWindowEx(
            ex,
            _CLASS_NAME,
            self.title,
            win32con.WS_POPUP,
            self.x,
            self.y,
            self.width,
            self.height,
            0,
            0,
            win32api.GetModuleHandle(None),
            None,
        )
        if not self.hwnd:
            raise RuntimeError('CreateWindowEx 失败')
        _instances[self.hwnd] = self

    def _create_dib(self) -> None:
        '''建 32bpp 顶朝下 DIB Section，并把像素内存地址记下来。'''
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.width
        # 负高度 = 顶朝下（第一行就是屏幕最上面一行），与 PIL 的内存布局一致
        bmi.bmiHeader.biHeight = -self.height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits = ctypes.c_void_p(0)
        self._hbitmap = _gdi32.CreateDIBSection(
            self._mem_dc,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits),
            None,
            0,
        )
        if not self._hbitmap:
            raise RuntimeError('CreateDIBSection 失败（错误码 %d）' % ctypes.get_last_error())
        self._bits = bits
        self._old_bitmap = _gdi32.SelectObject(self._mem_dc, self._hbitmap)

    # ------------------------------------------------------------------ 贴帧
    def set_image(self, img: Image.Image, x: Optional[int] = None, y: Optional[int] = None) -> None:
        '''
        把一张 RGBA 图贴到窗口上（尺寸不符则缩放）。

        @param img: PIL 图，模式不限（内部转 RGBA）
        @param x: 新的窗口左上角 X；None = 保持不变
        @param y: 新的窗口左上角 Y；None = 保持不变
        '''
        if self._destroyed or not self.hwnd or not self._bits:
            return
        if img.size != (self.width, self.height):
            img = img.resize((self.width, self.height), Image.BILINEAR)
        data = premultiply_bgra(img)
        # 直接写进 DIB 的像素内存：不走 SetBitmapBits，alpha 一个字节都不丢
        ctypes.memmove(self._bits, data, len(data))
        if x is not None:
            self.x = int(x)
        if y is not None:
            self.y = int(y)
        self._flush()
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            self.visible = True

    def _flush(self) -> None:
        '''把 memDC 的内容推上屏幕。'''
        pt_dst = _POINT(self.x, self.y)
        size = _SIZE(self.width, self.height)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        ok = _user32.UpdateLayeredWindow(
            self.hwnd,
            self._screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(size),
            self._mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
        if not ok:
            print('[dsh-pet] UpdateLayeredWindow 失败（错误码 %d）' % ctypes.get_last_error())

    # ------------------------------------------------------------------ 位置
    def move(self, x: int, y: int) -> None:
        '''移动窗口（保持尺寸与像素内容）。'''
        if self._destroyed or not self.hwnd:
            return
        x, y = int(x), int(y)
        if x == self.x and y == self.y:
            return
        self.x, self.y = x, y
        flags = win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER
        try:
            win32gui.SetWindowPos(self.hwnd, 0, x, y, 0, 0, flags)
        except Exception:  # noqa: BLE001
            pass

    def raise_topmost(self) -> None:
        '''重新置顶（被别的置顶窗口压住时用）。'''
        if self._destroyed or not self.hwnd or not self.topmost:
            return
        try:
            win32gui.SetWindowPos(
                self.hwnd,
                win32con.HWND_TOPMOST,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
            )
        except Exception:  # noqa: BLE001
            pass

    def show(self) -> None:
        '''显示窗口。'''
        if self._destroyed or not self.hwnd:
            return
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
        self.visible = True

    def hide(self) -> None:
        '''隐藏窗口。'''
        if self._destroyed or not self.hwnd:
            return
        win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        self.visible = False

    # ------------------------------------------------------------------ 消息
    def _on_message(self, msg: int, wparam: int, lparam: int) -> bool:
        '''窗口过程分发；返回 True 表示已处理（不再交回 DefWindowProc）。'''
        name = _MOUSE_MAP.get(msg)
        if name is not None:
            if self.on_mouse is not None:
                try:
                    cx, cy = win32api.GetCursorPos()
                except Exception:  # noqa: BLE001
                    cx, cy = self.x, self.y
                self.on_mouse(name, int(cx), int(cy))
            return True
        # 其余一律交回 DefWindowProc：分层窗口的 WM_NCHITTEST 必须走默认实现，
        # 它才会按位图 alpha 决定「点得到人、点不到空气」。
        return False

    def pump(self) -> bool:
        '''
        抽干消息队列（不阻塞）。必须由主循环每帧调用，否则收不到鼠标消息。

        @returns: False = 窗口已被销毁，调用方应退出主循环
        '''
        if self._destroyed or not self.hwnd:
            return False
        try:
            # 用 ctypes 直接调：pywin32 的 PeekMessage 只收 4 个参数，
            # 多传一个会抛 TypeError，被吞掉后整个消息泵就假死。
            msg = wintypes.MSG()
            while _user32.PeekMessageW(ctypes.byref(msg), self.hwnd, 0, 0, PM_REMOVE):
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:  # noqa: BLE001 - 窗口关闭瞬间的消息竞争
            print('[dsh-pet] 消息泵异常: %s' % e)
            return False
        try:
            if not win32gui.IsWindow(self.hwnd):
                self._destroyed = True
                return False
        except Exception:  # noqa: BLE001
            return False
        return True

    # ------------------------------------------------------------------ 释放
    def destroy(self) -> None:
        '''销毁窗口并释放全部 GDI 资源。'''
        if self._destroyed:
            return
        self._destroyed = True
        hwnd = self.hwnd
        self.hwnd = 0
        if hwnd:
            _instances.pop(hwnd, None)
            try:
                win32gui.DestroyWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass
        try:
            if self._mem_dc and self._old_bitmap:
                _gdi32.SelectObject(self._mem_dc, self._old_bitmap)
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._hbitmap:
                _gdi32.DeleteObject(self._hbitmap)
        except Exception:  # noqa: BLE001
            pass
        self._hbitmap = 0
        self._bits = ctypes.c_void_p(0)
        try:
            if self._mem_dc:
                _gdi32.DeleteDC(self._mem_dc)
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._screen_dc:
                _user32.ReleaseDC(0, self._screen_dc)
        except Exception:  # noqa: BLE001
            pass
        self._mem_dc = 0
        self._screen_dc = 0


def screen_size() -> Tuple[int, int]:
    '''主屏像素尺寸（物理像素，调用方应已声明 DPI 感知）。'''
    if not HAS_WIN32:
        return (1920, 1080)
    return (int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1)))


def work_area() -> Tuple[int, int, int, int]:
    '''
    主屏工作区 (x, y, w, h)：已扣掉任务栏。

    用 SystemParametersInfoW(SPI_GETWORKAREA) 取 RECT，再换算成 (x, y, w, h)：
    RECT 是四个边（left/top/right/bottom），直接当宽高用会让宠物掉到屏幕外。
    '''
    if not HAS_WIN32:
        return (0, 0, 1920, 1040)
    rect = _RECT()
    try:
        ok = _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        if ok:
            w = max(1, int(rect.right - rect.left))
            h = max(1, int(rect.bottom - rect.top))
            return (int(rect.left), int(rect.top), w, h)
    except Exception:  # noqa: BLE001
        pass
    w, h = screen_size()
    return (0, 0, w, h)


def enable_dpi_awareness() -> None:
    '''
    声明进程 DPI 感知。

    不做这一步，Windows 会把窗口位图按 96 DPI 拉伸，宠物在大屏上会糊，
    而且 GetSystemMetrics 拿到的是逻辑像素，算出来的角落位置会偏。
    '''
    if not HAS_WIN32:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE_V2
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass