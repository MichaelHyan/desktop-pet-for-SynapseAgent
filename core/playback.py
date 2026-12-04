# -*- coding: utf-8 -*-
'''
动画播放控制：换源、取帧、播完判定、末帧保持。
================================================================
等价于 dsh-pet 的 src/client/pet/animation/animation.ts（A/B 双缓冲换源）+ media.ts
（扩展名探测）。区别：

  * 上游用两个 `<video>` 元素交叉淡入；这里同一时刻只有一个 ffmpeg 解码器，
    换源时**保留上一帧画面**直到新解码器吐出第一帧，观感上等价（无黑闪）。
  * 上游靠 `video.ended` 事件；这里靠解码器 EOF（单次播放）判定播完。

帧率节奏交给 ffmpeg 的 `-re`：它按文件时间戳实时推帧，读线程阻塞读即可，
不必自己算 24fps 的间隔，也不会因为主循环抖动而加速/丢帧。
'''

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from PIL import Image

from .config import PetConfig
from .decoder import FrameDecoder, find_ffmpeg
from .sprite import frame_to_image


class Playback:
    '''
    一只宠物的当前动画。

    用法：play(name, once) 换源 → 每帧 poll() 取最新画面 → 播完由 poll() 报告。
    '''

    def __init__(self, cfg: PetConfig) -> None:
        self.cfg = cfg
        self.width = int(cfg.size)
        self.height = int(cfg.body_height)
        self.ffmpeg = find_ffmpeg()
        self.name: str = ''
        self.once: bool = True
        self._decoder: Optional[FrameDecoder] = None
        self._image: Optional[Image.Image] = None
        self._ended_reported: bool = False
        if not self.ffmpeg:
            print('[dsh-pet] 未找到 ffmpeg：动画将无法播放（可设环境变量 DSH_PET_FFMPEG 指定路径）')

    # ------------------------------------------------------------------ 换源
    def play(self, name: str, once: bool = True) -> bool:
        '''
        换到指定动画。

        @param name: 动画名（= assets/webm/<名字>.webm 的文件名主干）
        @param once: True = 播一次（播完上报）；False = 循环
        @returns: 是否成功开始播放（素材缺失/无 ffmpeg 返回 False）
        '''
        path = self.cfg.anim_path(name)
        if not path or not self.ffmpeg:
            if name:
                print('[dsh-pet] 动画素材缺失，跳过: %s' % name)
            return False
        self.close()
        self.name = name
        self.once = bool(once)
        self._ended_reported = False
        self._decoder = FrameDecoder(
            path,
            self.width,
            self.height,
            loop=not once,
            ffmpeg=self.ffmpeg,
        )
        return True

    # ------------------------------------------------------------------ 取帧
    def poll(self) -> Tuple[bool, bool]:
        '''
        取最新一帧（丢旧帧防积压）。

        @returns: (是否拿到新帧, 是否已播完)
        '''
        got = False
        dec = self._decoder
        if dec is not None:
            frame = dec.read()
            if frame is not None:
                got = True
                # 队列里若还有更新的帧，直接追到最新，避免落后于真实时间
                more = dec.read()
                while more is not None:
                    frame = more
                    more = dec.read()
                img = frame_to_image(frame, self.width, self.height)
                if img is not None:
                    self._image = img
            if self.once and not self._ended_reported and dec.at_end():
                self._ended_reported = True
                return got, True
        return got, False

    @property
    def image(self) -> Optional[Image.Image]:
        '''当前展示的帧（换源瞬间仍是上一段动画的末帧）。'''
        return self._image

    def is_playing(self) -> bool:
        '''是否有解码器在跑。'''
        return self._decoder is not None

    # ------------------------------------------------------------------ 关闭
    def close(self) -> None:
        '''停掉当前解码器（保留最后一帧画面，避免闪一下空白）。'''
        dec = self._decoder
        self._decoder = None
        if dec is not None:
            try:
                dec.close()
            except Exception:  # noqa: BLE001
                pass

    def reload_size(self) -> None:
        '''配置里的尺寸变了：重建解码器分辨率（下一次 play 生效）。'''
        self.width = int(self.cfg.size)
        self.height = int(self.cfg.body_height)