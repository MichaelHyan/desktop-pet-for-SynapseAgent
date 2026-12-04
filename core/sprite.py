# -*- coding: utf-8 -*-
'''
精灵合成：解码帧 → 镜像 / 倾斜 / 挤压 → 可直接贴窗的 RGBA 图。
================================================================
每帧的变换顺序与 dsh-pet 的渲染端一致：

  1. 镜像：facing == 'right' 时水平翻转（对应 CSS scaleX(-1)）
  2. 倾斜：飞行中身体随速度方向倾斜（flightTilt）
  3. 挤压：落地时的 Q 弹（非等比缩放，锚点在本体底部）

变换全部交给 PIL（C 实现），Python 只做参数计算；一帧 462x260 的翻转 + 缩放
在毫秒级，24fps 下不会成为瓶颈。
'''

from __future__ import annotations

import math
from typing import Optional

import numpy as np
from PIL import Image

from .physics import SQ_SQUASH, squash_scale


def frame_to_image(frame: bytes, width: int, height: int) -> Optional[Image.Image]:
    '''
    把 ffmpeg 的 RGBA 原始字节包成 PIL 图。

    @param frame: 长度必须恰好 width*height*4 的字节串
    @returns: RGBA 图；长度不符返回 None（解码器切换瞬间可能出现）
    '''
    need = width * height * 4
    if not frame or len(frame) != need:
        return None
    try:
        return Image.frombytes('RGBA', (width, height), frame)
    except Exception:  # noqa: BLE001
        return None


def mirror(img: Image.Image) -> Image.Image:
    '''水平镜像（facing=right）。FLIP_LEFT_RIGHT 返回副本。'''
    return img.transpose(Image.FLIP_LEFT_RIGHT)


def tilt_image(img: Image.Image, angle_deg: float) -> Image.Image:
    '''
    绕本体中心旋转。

    dsh-pet 的飞行倾斜贴的是速度方向；这里收到的已经是「身体该歪多少度」，
    直接用 bicubic 旋转，空出来的角保持透明。PIL 的 rotate 逆时针为正，
    屏幕坐标系 y 向下，所以取负。
    '''
    if abs(angle_deg) < 0.5:
        return img
    return img.rotate(-angle_deg, resample=Image.BICUBIC, expand=False)


def squash_image(img: Image.Image, scale_y: float) -> Image.Image:
    '''
    竖向挤压，锚点在**底部**（脚底贴地，压扁时脚不动）。

    scale_y < 1 = 压扁，> 1 = 拉长（回弹过冲）。横向按面积守恒略微加宽，
    Q 弹才不显得「瘦了」。
    '''
    if abs(scale_y - 1.0) < 0.01:
        return img
    w, h = img.size
    scale_y = max(0.2, float(scale_y))
    new_h = max(1, int(round(h * scale_y)))
    new_w = max(1, int(round(w * (1.0 / math.sqrt(scale_y)))))
    scaled = img.resize((new_w, new_h), Image.BILINEAR)
    out = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    out.paste(scaled, ((w - new_w) // 2, h - new_h), scaled)
    return out


def compose(
    img: Image.Image,
    facing: str = 'left',
    tilt_deg: float = 0.0,
    squash: float = 1.0,
) -> Image.Image:
    '''
    一次做完镜像 → 倾斜 → 挤压。

    @param img: 原始帧
    @param facing: 'right' 时水平镜像
    @param tilt_deg: 身体倾斜角（度），0 = 直立
    @param squash: 竖向缩放（1 = 正常，<1 压扁）
    @returns: 变换后的 RGBA 图，尺寸与入参一致
    '''
    out = img
    if facing == 'right':
        out = mirror(out)
    if abs(tilt_deg) >= 0.5:
        out = tilt_image(out, tilt_deg)
    if abs(squash - 1.0) >= 0.01:
        out = squash_image(out, squash)
    return out


def travel_angle(vx: float, vy: float) -> float:
    '''
    速度向量 → 身体倾斜角（度）。

    屏幕坐标系 y 向下：向右飞时 vx>0、vy≈0 → 0 度；向右下落时 vy>0 → 正角。
    速度太小视为静止。
    '''
    if abs(vx) < 1e-3 and abs(vy) < 1e-3:
        return 0.0
    return math.degrees(math.atan2(vy, vx))


def clamp_tilt(angle_deg: float, limit: float = 22.0) -> float:
    '''
    限制倾斜角。

    dsh-pet 的飞行倾斜只做小幅姿态修饰，整段翻转会让人物看起来在打滚；
    这里同样夹在正负 limit 内，落地后由调用方缓动回 0。
    '''
    return max(-limit, min(limit, angle_deg))


def squash_progress(elapsed_ms: float, duration_ms: float = 220.0, amp: float = SQ_SQUASH) -> Optional[float]:
    '''
    挤压动画进度 → scaleY。

    @param elapsed_ms: 从触发起过了多少毫秒
    @param duration_ms: 总时长
    @param amp: 最大下压幅度（landing_squash 的结果，0.55~0.8）
    @returns: scaleY；动画已结束返回 None
    '''
    if elapsed_ms < 0 or elapsed_ms > duration_ms:
        return None
    u = elapsed_ms / duration_ms
    return squash_scale(u, amp)


def tint_alpha(img: Image.Image, factor: float) -> Image.Image:
    '''整体透明度缩放（淡入淡出用）；factor 在 [0,1] 内。'''
    if factor >= 0.999:
        return img
    if factor <= 0.001:
        return Image.new('RGBA', img.size, (0, 0, 0, 0))
    arr = np.asarray(img.convert('RGBA'), dtype=np.uint16)
    arr[:, :, 3] = (arr[:, :, 3] * float(factor)).astype(np.uint16)
    return Image.fromarray(arr.astype(np.uint8), 'RGBA')