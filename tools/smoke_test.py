# -*- coding: utf-8 -*-
'''
离线自检：不建窗口，验证解码、合成、随机链、播完判定与 JSONC 解析。
================================================================
跑法：
    python tools/smoke_test.py

会在 tools/_out/ 下落几张图（合成前后的对照），便于肉眼确认 alpha 与变换正确。
任一断言失败即返回非零退出码。
'''

import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

OUT_DIR = os.path.join(BASE_DIR, 'tools', '_out')


def fail(msg):
    '''打印失败并退出。'''
    print('  [FAIL] %s' % msg)
    sys.exit(1)


def ok(msg):
    print('  [OK]   %s' % msg)


def main():
    '''逐项验证。'''
    os.makedirs(OUT_DIR, exist_ok=True)
    print('=== dsh-pet 离线自检 ===')

    # ------------------------------------------------------------ 1) JSONC
    from core import jsonc

    text = '{\n // 注释\n "a": 1, /* 块注释 */ "b": [1,2,],\n "url": "http://x/y",\n}'
    data = jsonc.loads(text)
    if data.get('a') != 1 or data.get('b') != [1, 2] or data.get('url') != 'http://x/y':
        fail('JSONC 解析结果不对: %r' % (data,))
    ok('JSONC 剥注释 + 尾逗号 + 保护字符串内的 //')

    # ------------------------------------------------------------ 2) 配置
    from core.config import load as load_config

    cfg = load_config()
    if not cfg.pool('idle'):
        fail('idle 池为空')
    if not cfg.anim_path(cfg.pool('idle')[0]):
        fail('待机素材缺失: %s' % cfg.pool('idle')[0])
    ok('配置载入：%s %dx%d，idle=%s' % (cfg.name, cfg.size, cfg.body_height, cfg.pool('idle')))

    # ------------------------------------------------------------ 3) 解码 + 合成
    from core.decoder import find_ffmpeg
    from core.playback import Playback
    from core.sprite import compose, frame_to_image

    if not find_ffmpeg():
        fail('找不到 ffmpeg')

    pb = Playback(cfg)
    name = cfg.pool('idle')[0]
    if not pb.play(name, once=False):
        fail('播放失败: %s' % name)
    img = None
    deadline = time.time() + 8.0
    while time.time() < deadline:
        got, _ended = pb.poll()
        if got and pb.image is not None:
            img = pb.image
            break
        time.sleep(0.02)
    pb.close()
    if img is None:
        fail('8 秒内没取到任何一帧')

    # alpha 必须真的存在：背景近 0、人物近 255
    a = img.getchannel('A')
    lo, hi = a.getextrema()
    if hi < 200:
        fail('alpha 最大只有 %d，说明没解出透明通道' % hi)
    ok('解出 RGBA 帧 %dx%d，alpha 范围 %d~%d' % (img.width, img.height, lo, hi))

    img.save(os.path.join(OUT_DIR, 'frame_raw.png'))

    # 合成：镜像 + 倾斜 + 挤压
    composed = compose(img, facing='right', tilt_deg=10.0, squash=0.7)
    composed.save(os.path.join(OUT_DIR, 'frame_composed.png'))
    if composed.size != img.size:
        fail('合成后尺寸变了: %r vs %r' % (composed.size, img.size))
    ok('合成（镜像+倾斜+挤压）尺寸保持不变')

    # 预乘 alpha
    from core.win_layer import premultiply_bgra

    raw = premultiply_bgra(img)
    if len(raw) != img.width * img.height * 4:
        fail('预乘 BGRA 长度不对: %d' % len(raw))
    ok('预乘 BGRA 字节长度 %d' % len(raw))

    # ------------------------------------------------------------ 4) 随机链
    from core.animator import Animator

    played = []
    anim = Animator(cfg)
    anim.on_play = lambda n, once: played.append((n, once))
    for _ in range(200):
        anim.pick_next()
    if len(played) < 200:
        fail('随机链产出不足: %d' % len(played))
    names = [n for n, _ in played]
    if any(not n for n in names):
        fail('随机链产出了空动画名')
    ok('随机链掷骰 200 次，全部产出非空动画（分类数 %d）' % len({n for n in names}))

    # ------------------------------------------------------------ 5) 播完判定
    anim2 = Animator(cfg)
    events = []
    anim2.on_play = lambda n, once: events.append((n, once))
    turn_anim = cfg.pool('turn')[0] if cfg.pool('turn') else None
    if turn_anim:
        anim2.current = turn_anim
        before = anim2.facing
        cue = anim2.handle_ended()
        if cue.get('kind') != 'turn':
            fail('转向动画播完应判 turn，实际 %r' % (cue,))
        if anim2.facing == before:
            fail('转向动画播完后朝向没翻转')
        ok('转向动画播完 → 翻转朝向（%s → %s）' % (before, anim2.facing))

    click_anim = cfg.pool('clicks')[0] if cfg.pool('clicks') else None
    if click_anim:
        anim2.current = click_anim
        anim2.facing = 'left'
        cue = anim2.handle_ended()
        if cue.get('kind') not in ('interaction-done', 'interaction-done-resume'):
            fail('点击回应播完应判 interaction-done，实际 %r' % (cue,))
        ok('点击回应播完 → 回待机或恢复档位（%s）' % cue.get('kind'))

    # ------------------------------------------------------------ 6) 睡觉三段
    if cfg.has_sleep():
        seq = []
        sleeper = Animator(cfg)
        sleeper.on_play = lambda n, once: seq.append(n)
        if not sleeper.start_sleep():
            fail('有 sleep 配置却起不来')
        if not sleeper.sleeping():
            fail('入睡后 sleeping() 应为 True')
        sleeper.handle_ended()          # start 播完 → loop
        if sleeper.sleep_phase() != 'loop':
            fail('start 播完应进入 loop，实际 %r' % sleeper.sleep_phase())
        sleeper.wake()
        if sleeper.sleep_phase() != 'end':
            fail('wake 后应为 end，实际 %r' % sleeper.sleep_phase())
        sleeper.handle_ended()          # end 播完 → 醒
        if sleeper.sleeping():
            fail('end 播完应醒来')
        ok('睡觉三段推进正常：%s' % ' → '.join(seq))
    else:
        ok('该条目没有 sleep 配置，跳过睡觉测试')

    # ------------------------------------------------------------ 7) 菜单树
    from core import menu as menu_mod

    groups = menu_mod.build_tree(cfg.animations)
    if not groups:
        fail('菜单树为空')
    all_names = menu_mod.all_animation_names(cfg.animations)
    missing = [n for n in all_names if not cfg.anim_path(n)]
    ok('菜单树 %d 个分类 / %d 个可点播动画（缺素材 %d）' % (len(groups), len(all_names), len(missing)))

    print('=== 自检通过，对照图在 %s ===' % OUT_DIR)
    return 0


if __name__ == '__main__':
    sys.exit(main())