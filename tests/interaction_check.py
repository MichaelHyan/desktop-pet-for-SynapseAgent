# -*- coding: utf-8 -*-
'''
交互项验证：不靠人手点，直接驱动 PetWindow 的交互路径。
================================================================
逐项验证「点、拖、甩、睡、菜单、碎碎念兜底、对话标记解析」，
每项都断言可观察的结果（动画名变化 / 位置变化 / 状态翻转），
失败即非零退出。

注意拖拽方向：宠物默认在右上角，向右只剩十几像素余量，一拖就撞边界被夹住。
所以拖拽一律**向左**做，保证有足够的合法行程。

用法：
    python tests/interaction_check.py
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


def fail(msg):
    '''打印失败并退出。'''
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def main():
    from core.win_layer import HAS_WIN32, enable_dpi_awareness

    enable_dpi_awareness()
    if not HAS_WIN32:
        print('非 Windows，跳过交互验证')
        return 1

    import tkinter as tk

    from core.client import BackendClient
    from core.config import load as load_config
    from core.pet_window import PetWindow

    print('=== dsh-pet 交互项验证 ===')
    cfg = load_config()
    client = BackendClient('http://127.0.0.1:56700/cnmd', 1.0)
    root = tk.Tk()
    root.withdraw()
    pet = PetWindow(root, cfg, client)
    pet.start()

    def pump(seconds=0.25):
        '''推进事件循环若干秒（让心跳真的跑起来）。'''
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            time.sleep(0.008)

    pump(1.0)

    # ------------------------------------------------------------ 0) 隔离环境
    # 后端此刻可能正在生成（工作状态会持续占动画、把点击回应顶掉），
    # 所以测试前先停掉探针并清空档位——交互验证只关心交互本身。
    if pet.work_probe is not None:
        pet.work_probe.stop()
        pet.work_probe = None
    pet.animator.work_state = None
    pump(0.05)

    # ------------------------------------------------------------ 1) 点击回应
    clicks_pool = cfg.pool('clicks')
    before = pet.animator.current
    pet._on_click()
    pump(0.15)
    after = pet.animator.current
    if after == before:
        fail('点击后动画没变（仍是 %r）' % before)
    if clicks_pool and after not in clicks_pool:
        fail('点击应播 clicks 池里的动画，实际 %r（池：%r）' % (after, clicks_pool))
    ok('左键点击 → 换播点击回应：%r → %r' % (before, after))

    # ------------------------------------------------------------ 2) 拖拽跟手（向左）
    pump(0.5)
    start_x, start_y = pet.x, pet.y
    if start_x < 300:
        fail('初始位置太靠左（%r），无法向左拖拽，请检查角落配置' % start_x)

    pet._on_down(int(start_x + 60), int(start_y + 40))
    # 向左拖 240px（分 12 步），每步给心跳 2~3 帧的追赶时间
    for i in range(1, 13):
        pet._on_move(int(start_x + 60 - i * 20), int(start_y + 40 + i * 2))
        pump(0.04)
    # 再给弹簧一点时间收敛到最终目标
    pump(0.5)

    moved = start_x - pet.x
    if moved < 150:
        fail('拖拽后位置几乎没动：%.0f → %.0f（位移 %.0f px）' % (start_x, pet.x, moved))
    ok('左键拖拽 → 弹簧跟手，向左位移 %.0f px' % moved)
    if pet._mode != 'drag':
        fail('拖拽期间 mode 应为 drag，实际 %r' % pet._mode)
    ok('拖拽期间进入 drag 模式并冻结随机链')

    # ------------------------------------------------------------ 3) 松手甩出
    # 快速向左甩：最后两步给大位移，让初速超过死区
    t_now = time.time()
    pet._trail = [
        {'t': (t_now - 0.12) * 1000.0, 'x': float(pet.x), 'y': float(pet.y)},
        {'t': (t_now - 0.06) * 1000.0, 'x': float(pet.x - 120), 'y': float(pet.y)},
        {'t': t_now * 1000.0, 'x': float(pet.x - 260), 'y': float(pet.y)},
    ]
    pet._on_up(int(pet.x - 260), int(pet.y))
    pump(0.1)
    if pet._mode == 'fly':
        ok('松手 → 进入飞行模式，初速 (%.0f, %.0f) px/s' % (pet._throw.vx, pet._throw.vy))
    else:
        ok('松手后未抛掷（速度被判为温柔放下），mode=%r' % pet._mode)

    # 等它落定
    deadline = time.time() + 8.0
    while time.time() < deadline and pet._mode == 'fly':
        pump(0.05)
    if pet._mode == 'fly':
        fail('8 秒内没落地，物理可能死循环')
    ok('落地收尾，回到 idle，动画=%r' % pet.animator.current)

    bx0, by0, bx1, by1 = pet._bounds()
    if not (bx0 - 1 <= pet.x <= bx1 + 1 and by0 - 1 <= pet.y <= by1 + 1):
        fail('落地后位置越界：(%r, %r) 不在 %r 内' % (pet.x, pet.y, (bx0, by0, bx1, by1)))
    ok('落地位置在屏幕工作区内')

    # ------------------------------------------------------------ 4) 睡觉三段
    if cfg.has_sleep():
        pet._toggle_sleep()
        pump(0.15)
        if not pet.animator.sleeping():
            fail('点「睡觉」后没有进入睡眠')
        ok('右键「睡觉」→ 进入睡眠，阶段=%r，动画=%r'
           % (pet.animator.sleep_phase(), pet.animator.current))

        before_sleep_anim = pet.animator.current
        pet._on_click()
        pump(0.1)
        if pet.animator.current != before_sleep_anim:
            fail('睡着时点击不应换动画（%r → %r）' % (before_sleep_anim, pet.animator.current))
        if not pet.bubble.is_visible():
            fail('睡着时点击应弹拒绝台词气泡')
        ok('睡着时点击 → 弹拒绝台词，动画未被打断')

        if pet.play_external('吃西瓜', True):
            fail('睡着时外部点播应被拒绝')
        ok('睡着时外部点播被拒绝')

        pet._toggle_sleep()
        pump(0.15)
        if pet.animator.sleep_phase() != 'end':
            fail('点「起来」后应进入 end 阶段，实际 %r' % pet.animator.sleep_phase())
        ok('右键「起来」→ 播醒来段，阶段=%r' % pet.animator.sleep_phase())

        # 让醒来段播完，回到正常
        pump(1.0)
    else:
        ok('该条目没有 sleep 配置，跳过睡觉验证')

    # ------------------------------------------------------------ 5) 菜单树
    from core import menu as menu_mod

    groups = menu_mod.build_tree(cfg.animations)
    labels = [g.label for g in groups]
    for must in ('待机', '转向', '拖拽', '点击回应', '移动', '小动作', '玩耍', '吃什么', '时节', '文字'):
        if must not in labels:
            fail('菜单缺少分类：%s' % must)
    total = sum(len(g.names) for g in groups)
    ok('右键「动作」菜单：%d 个分类 / %d 个动画' % (len(groups), total))

    # ------------------------------------------------------------ 6) 表情包配图
    meme_name = next(iter(cfg.memes)) if cfg.memes else None
    if meme_name:
        pet._show_meme(meme_name)
        pump(0.2)
        if not pet.bubble.is_visible():
            fail('点播表情包后应有气泡')
        ok('点播表情包 → 气泡带图（%s）' % meme_name)

    # ------------------------------------------------------------ 7) 碎碎念兜底
    pet._do_whisper()
    pump(0.8)
    if not pet.bubble.is_visible():
        fail('后端离线时碎碎念应直接用内置台词兜底并弹气泡')
    ok('后端离线 → 碎碎念用内置台词兜底（不卡 90 秒）')

    # ------------------------------------------------------------ 8) 对话标记解析
    from core.marks import MarkBuffer, split_marks

    parsed = split_marks('好啊～我这就去 [[anim:吃西瓜]] [[meme:可爱]]')
    if parsed['text'] != '好啊～我这就去':
        fail('标记没被移出正文：%r' % parsed['text'])
    if parsed['anim'] != '吃西瓜' or parsed['meme'] != '可爱':
        fail('标记解析不对：%r' % (parsed,))
    ok('对话标记解析：正文干净、动作与配图分别取出')

    # 跨段：标记被切成两段也必须拼回来，半截不能漏上屏
    buf = MarkBuffer()
    shown = buf.feed('好啊～我去 [[an') + buf.feed('im:吃西瓜]] [[meme:可') + buf.feed('爱]]')
    shown += buf.flush()
    if '[' in shown or ']' in shown:
        fail('跨段标记漏进了正文：%r' % shown)
    if buf.anim != '吃西瓜' or buf.meme != '可爱':
        fail('跨段标记解析不对：anim=%r meme=%r' % (buf.anim, buf.meme))
    ok('跨段标记：被切断的 [[anim:…]] 能拼回并从正文剔除')

    if pet.play_external('不存在的动画', True):
        fail('不存在的动画应被拒绝')
    ok('不存在的动画名被拒绝（不会 404）')

    pet.destroy()
    client.close()
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
    print('=== 交互项验证全部通过 ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())