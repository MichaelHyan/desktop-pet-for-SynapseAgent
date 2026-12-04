# -*- coding: utf-8 -*-
'''
ffmpeg RGBA 帧解码器
================================================================
dsh-pet 在浏览器/Electron 里用 `<video>` 播 VP9-alpha 的 webm。本插件是独立的
Python 进程，没有浏览器，所以用 ffmpeg 把 webm 解成 **RGBA 原始帧流**，再由
UI 层贴进 Win32 分层窗口（UpdateLayeredWindow，逐像素 alpha）。

**关键坑（实测确认）**：ffmpeg 默认选到的 VP9 解码器会**丢弃 alpha 通道**，
解出来的 RGBA 每帧 alpha 恒为 255（整块不透明黑底）。必须显式指定
`-c:v libvpx-vp9` 才能拿到真正的逐像素透明：

    默认：        alpha min/max = 255/255   ← 错，贴上去是黑框
    -c:v libvpx-vp9: alpha min/max = 0/255  ← 对

其他要点：
  * `-pix_fmt rgba` 让 ffmpeg 输出 32 位 RGBA 原始帧。
  * `-re` 按文件时间戳**实时**推帧，24fps 的视频自然就是 24fps，读线程只管
    阻塞读，节奏由 ffmpeg 掌握，不必自己算帧间隔。
  * `-stream_loop -1` 用于循环动画（待机等）；单次播放不加，读到 EOF 即结束。

读线程 + 小容量队列：UI 每帧取最新的那一张，队列满了丢最旧的，
保证「解码跟不上」时表现为掉帧而不是积压延迟。
'''

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading

IS_WIN = sys.platform.startswith('win')

#: 创建子进程时不弹控制台窗口（Windows）。
_NO_WINDOW = 0x08000000 if IS_WIN else 0

#: 能保住 alpha 的 VP9 解码器名。webm（VP9-alpha）一律显式指定它。
_VP9_DECODER = 'libvpx-vp9'


def find_ffmpeg() -> str | None:
    '''
    定位 ffmpeg 可执行文件。

    查找顺序：环境变量 DSH_PET_FFMPEG → PATH → 插件自带 bin/ → 常见安装路径。
    @returns: 可执行文件绝对路径；找不到返回 None（调用方应禁用动画并提示）。
    '''
    env = os.environ.get('DSH_PET_FFMPEG')
    if env and os.path.isfile(env):
        return env
    found = shutil.which('ffmpeg')
    if found:
        return found
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local = os.path.join(base, 'bin', 'ffmpeg.exe' if IS_WIN else 'ffmpeg')
    if os.path.isfile(local):
        return local
    for cand in (
        'D:/git/ffmpeg/bin/ffmpeg.exe',
        'C:/ffmpeg/bin/ffmpeg.exe',
        'C:/Program Files/ffmpeg/bin/ffmpeg.exe',
        '/usr/bin/ffmpeg',
        '/usr/local/bin/ffmpeg',
        '/opt/homebrew/bin/ffmpeg',
    ):
        if os.path.isfile(cand):
            return cand
    return None


class FrameDecoder:
    '''
    单个 webm 的 RGBA 帧流。

    生命周期：构造即开始解码 → 反复 read() 取帧 → close() 释放子进程。
    `loop=True` 时永不 EOF；`loop=False` 时读到结尾后 at_end() 变真。
    '''

    def __init__(
        self,
        path: str,
        width: int,
        height: int,
        loop: bool = False,
        ffmpeg: str | None = None,
        queue_size: int = 4,
    ) -> None:
        self.path = path
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.frame_bytes = self.width * self.height * 4
        self.loop = loop
        self._q: 'queue.Queue[bytes]' = queue.Queue(maxsize=max(1, queue_size))
        self._closed = threading.Event()
        self._eof = False
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._ffmpeg = ffmpeg or find_ffmpeg()
        if self._ffmpeg:
            self._spawn()

    # ------------------------------------------------------------------ 启动
    def _build_command(self) -> list[str]:
        '''
        拼 ffmpeg 命令。

        `-c:v` 与 `-re` / `-stream_loop` 都是 **input option**，必须排在 `-i` 之前；
        放错位置就变成对输出流生效，alpha 照样丢、循环照样不生效。
        '''
        cmd = [self._ffmpeg or 'ffmpeg', '-v', 'error', '-nostdin']
        # 保住 alpha：只对 webm（VP9）指定，其他容器交给 ffmpeg 自选默认解码器
        if self.path.lower().endswith('.webm'):
            cmd += ['-c:v', _VP9_DECODER]
        cmd += ['-re']
        if self.loop:
            cmd += ['-stream_loop', '-1']
        cmd += [
            '-i',
            self.path,
            '-vf',
            'scale=%d:%d:flags=bicubic' % (self.width, self.height),
            '-f',
            'rawvideo',
            '-pix_fmt',
            'rgba',
            '-',
        ]
        return cmd

    def _spawn(self) -> None:
        '''起子进程 + 读线程。'''
        try:
            self._proc = subprocess.Popen(
                self._build_command(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except Exception as e:  # noqa: BLE001
            print('[dsh-pet] ffmpeg 启动失败: %s' % e)
            self._proc = None
            self._eof = True
            return
        self._thread = threading.Thread(target=self._read_loop, name='dsh-pet-decoder', daemon=True)
        self._thread.start()

    def _read_loop(self) -> None:
        '''阻塞读满一帧就入队；队列满则丢最旧，避免延迟越积越多。'''
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._eof = True
            return
        stream = proc.stdout
        size = self.frame_bytes
        buf = bytearray(size)
        view = memoryview(buf)
        while not self._closed.is_set():
            got = 0
            while got < size:
                n = stream.readinto(view[got:])
                if not n:
                    self._eof = True
                    return
                got += n
            frame = bytes(buf)
            if not self._push(frame):
                return

    def _push(self, frame: bytes) -> bool:
        '''入队；满则淘汰最旧。返回 False 表示解码器已关闭。'''
        try:
            self._q.put_nowait(frame)
            return True
        except queue.Full:
            pass
        try:
            self._q.get_nowait()
        except queue.Empty:
            pass
        if self._closed.is_set():
            return False
        try:
            self._q.put_nowait(frame)
        except queue.Full:
            pass
        return True

    # ------------------------------------------------------------------ 取帧
    def read(self) -> bytes | None:
        '''非阻塞取一帧 RGBA 原始字节；暂时没有返回 None。'''
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def at_end(self) -> bool:
        '''单次播放是否已读完（循环动画永远为 False）。'''
        return (not self.loop) and self._eof and self._q.empty()

    def alive(self) -> bool:
        '''是否还能出帧（未关闭且未读完）。'''
        return not self._closed.is_set() and not self.at_end()

    # ------------------------------------------------------------------ 关闭
    def close(self) -> None:
        '''停子进程；读线程在 readinto 返回 0 后自然退出。'''
        if self._closed.is_set():
            return
        self._closed.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def __del__(self) -> None:  # pragma: no cover - 兜底释放
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass