# -*- coding: utf-8 -*-
'''
拖拽抛掷物理：常量、弹簧跟手、接触求解、抛掷积分、挤压曲线。
================================================================
逐条移植 dsh-pet 的 src/shared/physics/*.ts，参数与公式保持一致，
这样原版与人造版的手感相同（同样的重力、反弹、摩擦、软钳速）。

纯计算，不依赖 GUI；dt 由调用方按帧传入（秒）。
'''

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------- 常 量
SPRING_K = 200.0           # 拖拽弹簧刚度
SPRING_C = 30.0            # 拖拽弹簧阻尼（过阻尼，不 overshoot）
TRAIL_KEEP_MS = 200.0      # 拖拽轨迹保留窗口
RELEASE_WINDOW_MS = 150.0  # 初速估算窗口
RELEASE_STALE_MS = 150.0   # 松手前停顿超过它即温柔放下
MIN_SPAN_MS = 20.0         # 窗口太短视为不可估算
SEG_MIN_DT_MS = 8.0        # 分段速度的最小 dt
DEAD_ZONE_SPEED = 500.0    # 低于此速度不抛
MAX_THROW_SPEED = 3600.0   # 甩出速度软上限
PEAK_WEIGHT = 0.5          # 初速大小加权
ACCEL_REF = 8000.0         # 参考加速度
ACCEL_GAIN_MAX = 0.6       # 加速度增益上限
REST_NORMAL = 40.0         # 法向速度低于它即贴住
REST_TANGENT = 15.0        # 切向速度低于它认为已静止
REST_NORMAL_EPS = 1.0      # 判静止的法向容差
MAX_STEP_DT = 0.05         # 单步最大 dt
SQ_SQUASH = 0.55           # 下压幅度
SQ_SOFT_SPEED = 300.0      # 轻落速度基准
SQ_HARD_SPEED = 1500.0     # 重砸速度上限
SQ_MAX_SQUASH = 0.55       # 落地最大下压幅度
THROW_SPEED_ANCHOR = 1200.0
SLINGSHOT_REF_RATIO = 0.6

#: 接触面法向（指向可通行一侧）
CONTACT_NORMALS: Dict[str, Tuple[float, float]] = {
    'left': (1.0, 0.0),
    'right': (-1.0, 0.0),
    'ceiling': (0.0, 1.0),
    'floor': (0.0, -1.0),
}


class Physics:
    '''
    成品物理参数（对应 config.jsonc 的 physics 段）。

    只存取值，不含状态；抛掷积分由 ThrowState 承担。
    '''

    def __init__(
        self,
        gravity: float = 1400.0,
        restitution: float = 0.78,
        ground_friction: float = 2.5,
        ceiling_bounce: bool = True,
        throw_power: float = 1.0,
    ) -> None:
        self.gravity = float(gravity)
        self.restitution = float(restitution)
        self.ground_friction = float(ground_friction)
        self.ceiling_bounce = bool(ceiling_bounce)
        self.throw_power = float(throw_power) if throw_power else 1.0


def spring_step(v: float, x: float, target: float, dt: float, power: float = 1.0) -> float:
    '''
    过阻尼弹簧单轴速度步进：调用方随后 x += v*dt。

    power = 总力度（K/C 同乘：系统形态不变，收敛速度快 p 倍）。
    '''
    return v + ((target - x) * SPRING_K - v * SPRING_C) * power * dt


def soft_clamp_speed(speed: float) -> float:
    '''软钳速：cap 乘 (1 - exp(-s/cap))，任意速度下单调可区分、渐近不超过 cap。'''
    if speed <= 0:
        return 0.0
    return MAX_THROW_SPEED * (1.0 - math.exp(-speed / MAX_THROW_SPEED))


def resolve_contact(
    vx: float,
    vy: float,
    edge: str,
    phys: Physics,
    dt: float,
) -> Tuple[float, float, float, float]:
    '''
    求一次接触后的速度：法向按恢复系数反弹，低于阈值即贴住；切向只按摩擦衰减。

    @returns: (vx, vy, normalSpeed, tangentSpeed)
    '''
    nx, ny = CONTACT_NORMALS[edge]
    tx, ty = -ny, nx
    vn = vx * nx + vy * ny
    vt = vx * tx + vy * ty
    normal_speed = 0.0 if abs(vn) < REST_NORMAL else abs(vn) * phys.restitution
    tangent_speed = vt * max(0.0, 1.0 - phys.ground_friction * dt)
    return (
        normal_speed * nx + tangent_speed * tx,
        normal_speed * ny + tangent_speed * ty,
        normal_speed,
        tangent_speed,
    )


def is_resting_on_contacts(edges: List[str], vx: float, vy: float) -> bool:
    '''本步接触是否都已静止：每个接触面的法向速度接近 0 且切向速度低于阈值。'''
    if not edges:
        return False
    for edge in edges:
        nx, ny = CONTACT_NORMALS[edge]
        normal = abs(vx * nx + vy * ny)
        tangent = abs(vx * -ny + vy * nx)
        if not (normal < REST_NORMAL_EPS and tangent < REST_TANGENT):
            return False
    return True


class ThrowState:
    '''
    抛体状态与单步积分（对应 throw.ts 的 ThrowState / throwStep）。

    bounds = (minX, minY, maxX, maxY)：包围盒左上角的允许活动范围。
    '''

    def __init__(self, x: float = 0.0, y: float = 0.0, vx: float = 0.0, vy: float = 0.0) -> None:
        self.x = float(x)
        self.y = float(y)
        self.vx = float(vx)
        self.vy = float(vy)

    def resting(self) -> bool:
        '''速度已可忽略（调用方据此停止物理帧）。'''
        return abs(self.vx) < REST_TANGENT and abs(self.vy) < REST_NORMAL

    def step(
        self,
        dt_raw: float,
        bounds: Tuple[float, float, float, float],
        phys: Physics,
    ) -> Dict[str, object]:
        '''单步积分与边界反弹；返回本步的碰边信息。'''
        dt = min(max(dt_raw, 0.0), MAX_STEP_DT)
        min_x, min_y, max_x, max_y = bounds
        vx, vy = self.vx, self.vy
        x, y = self.x, self.y
        vy += phys.gravity * dt
        x += vx * dt
        y += vy * dt
        bounced = False
        hit: Optional[Tuple[str, float]] = None
        contacts: List[str] = []

        def record(edge: str, speed: float) -> None:
            nonlocal hit
            contacts.append(edge)
            if hit is None or speed > hit[1]:
                hit = (edge, speed)

        if x < min_x:
            record('left', abs(vx))
            x = min_x
            vx, vy, _, _ = resolve_contact(vx, vy, 'left', phys, dt)
            bounced = True
        elif x > max_x:
            record('right', abs(vx))
            x = max_x
            vx, vy, _, _ = resolve_contact(vx, vy, 'right', phys, dt)
            bounced = True
        if y < min_y:
            if phys.ceiling_bounce:
                record('ceiling', abs(vy))
                y = min_y
                vx, vy, _, _ = resolve_contact(vx, vy, 'ceiling', phys, dt)
                bounced = True
        elif y >= max_y:
            record('floor', abs(vy))
            y = max_y
            vx, vy, _, _ = resolve_contact(vx, vy, 'floor', phys, dt)
            bounced = True

        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        return {
            'bounced': bounced,
            'atRest': is_resting_on_contacts(contacts, vx, vy),
            'hit': hit,
            'contacts': contacts,
        }


def trim_trail(trail: List[dict], now: float) -> List[dict]:
    '''剔除保留窗口外的旧采样（采样按时间追加，只需从头裁）。'''
    cutoff = now - TRAIL_KEEP_MS
    i = 0
    while i < len(trail) and trail[i]['t'] < cutoff:
        i += 1
    return trail if i == 0 else trail[i:]


def estimate_release_velocity(
    trail: List[dict],
    now: float,
    phys: Physics,
) -> Optional[Tuple[float, float]]:
    '''
    由拖拽轨迹估算松手初速 (vx, vy)，px/s。

    方向取窗口首末端点位移（抗抖）；大小 = 端点平均与窗口峰值按 PEAK_WEIGHT 加权，
    末段仍在加速时按 ACCEL_REF 给增益，再过软钳速并乘 physics.throwPower。

    @returns: 初速；None = 温柔放下（轨迹为空 / 停留过久 / 窗口太短 / 低于死区）
    '''
    if not trail:
        return None
    last = trail[-1]
    if now - last['t'] > RELEASE_STALE_MS:
        return None
    win = [s for s in trail if now - s['t'] <= RELEASE_WINDOW_MS]
    if len(win) < 2:
        return None
    t0, x0, y0 = win[0]['t'], win[0]['x'], win[0]['y']
    t1, x1, y1 = win[-1]['t'], win[-1]['x'], win[-1]['y']
    span_ms = t1 - t0
    if span_ms < MIN_SPAN_MS:
        return None
    base_vx = ((x1 - x0) / span_ms) * 1000.0
    base_vy = ((y1 - y0) / span_ms) * 1000.0
    base_speed = math.hypot(base_vx, base_vy)
    if base_speed < 1e-6:
        return None

    seg_speeds: List[Tuple[float, float]] = []
    px, py, pt = x0, y0, t0
    for s in win[1:]:
        d = s['t'] - pt
        if d >= SEG_MIN_DT_MS:
            seg_speeds.append((math.hypot(s['x'] - px, s['y'] - py) / d * 1000.0, s['t']))
            px, py, pt = s['x'], s['y'], s['t']
    peak_speed = max((v for v, _ in seg_speeds), default=base_speed)

    accel = 0.0
    if len(seg_speeds) >= 2:
        last_seg = seg_speeds[-1]
        first_seg = seg_speeds[0]
        dt_s = max((last_seg[1] - first_seg[1]) / 1000.0, MIN_SPAN_MS / 1000.0)
        accel = (last_seg[0] - first_seg[0]) / dt_s

    before = ((1 - PEAK_WEIGHT) * base_speed + PEAK_WEIGHT * peak_speed) * (
        1.0 + min(max(accel, 0.0) / ACCEL_REF, 1.0) * ACCEL_GAIN_MAX
    )
    speed = soft_clamp_speed(before) * phys.throw_power
    if speed < DEAD_ZONE_SPEED:
        return None
    return (base_vx / base_speed * speed, base_vy / base_speed * speed)


def throw_velocity(angle_deg: float, power: float) -> Tuple[float, float]:
    '''
    抛掷指令的 (angle, power) 换算成初速度 (vx, vy)，px/s。

    angle 单位度，0 = 正右、逆时针为正——屏幕 y 向下，所以 vy 取负。
    '''
    speed = soft_clamp_speed(power * THROW_SPEED_ANCHOR)
    rad = math.radians(angle_deg)
    return (math.cos(rad) * speed, -math.sin(rad) * speed)


def landing_squash(impact_speed: float) -> float:
    '''落地冲击速度换算下压幅度（速度越大压得越狠）。'''
    t = min(max((abs(impact_speed) - SQ_SOFT_SPEED) / (SQ_HARD_SPEED - SQ_SOFT_SPEED), 0.0), 1.0)
    return min(0.8, 1.0 - t * (1.0 - SQ_MAX_SQUASH))


def squash_scale(u: float, squash: float = SQ_SQUASH) -> float:
    '''
    Q 弹挤压曲线：u 在 [0,1] 内递进 → scaleY。

    下压段（0~0.45）ease-in 压缩，回弹段（0.45~1）easeOutBack 带回一点过冲。
    '''
    if u < 0.45:
        p = u / 0.45
        return 1.0 - (1.0 - squash) * p * p
    p = (u - 0.45) / 0.55
    c1 = 1.70158
    c3 = c1 + 1.0
    f = 1.0 + c3 * (p - 1.0) ** 3 + c1 * (p - 1.0) ** 2
    return min(1.12, squash + (1.0 - squash) * max(f, 0.0))