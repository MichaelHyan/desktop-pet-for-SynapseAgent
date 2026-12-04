# -*- coding: utf-8 -*-
'''
dsh-pet 桌宠插件（SynapseAgent Addon）
================================================================
把 dsh-pet 的动画逻辑与素材搬到 SynapseAgent：一个逐像素透明的桌面窗口，
用 ffmpeg 实时解码 VP9-alpha 的 webm，自己跑随机动画链、拖拽抛掷物理、
睡觉与碎碎念，右键菜单可点播任意动画。

**提示词架构**：人设、碎碎念、说梦话、天气、黄历的做法规程全部写在本插件
根目录的 `prompt.md` 里，由 `core/promptkit.py` 一次性组装。之后这些功能
只往后端发一句触发词（`（碎碎念）`、`（天气 北京）`）。

但这套规程要靠 `#bot prompt PROMPTOVERWRITE` 才装得进后端，而该指令
**会清空当前会话**（`set_prompt` 重置 messages）。所以：

  * `prompt.overwriteEnabled = false`（默认）：启动不装，碎碎念走本地台词兜底，
    小功能提示「需要先装入提示词」——不会污染用户正在进行的对话；
  * `= true`：启动后在后台装一次，装成功才启用触发词路径。

也可随时右键菜单「装入提示词（会重置会话）」手动装。

后端不提供的功能（结构化事件流、余额、天气接口、语音等）在插件里
**明确不做处理**，逐条列在 docs/交互对照表.md。

用法：
    python main.py            正常启动
    python main.py --check    只做自检（依赖 / 素材 / 提示词 / 后端连通），不建窗口

标准入口（插件规范要求本文件为固定启动点）：
    主程序按 addon/config.json 的 enabled 列表，以独立控制台窗口拉起本文件。
'''

from __future__ import annotations

import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)


def _check() -> int:
    '''
    自检：依赖、素材、提示词、后端连通性。

    @returns: 进程退出码（0 = 全通过）
    '''
    problems = 0
    print('=== dsh-pet 插件自检 ===')

    # 1) 依赖
    for mod, why in (
        ('tkinter', '界面（气泡 / 菜单 / 对话窗）'),
        ('PIL', '图像合成'),
        ('numpy', '预乘 alpha 加速'),
        ('requests', '与后端通讯'),
        ('win32gui', 'pywin32：分层窗口'),
    ):
        try:
            __import__(mod)
            print('  [OK]   %-10s %s' % (mod, why))
        except Exception as e:  # noqa: BLE001
            problems += 1
            print('  [FAIL] %-10s %s —— %s' % (mod, why, e))

    # 2) ffmpeg
    from core.decoder import find_ffmpeg

    ff = find_ffmpeg()
    if ff:
        print('  [OK]   ffmpeg     %s' % ff)
    else:
        problems += 1
        print('  [FAIL] ffmpeg     未找到：动画无法播放。可设环境变量 DSH_PET_FFMPEG 指向可执行文件')

    # 3) 配置与素材
    from core.config import load as load_config

    try:
        cfg = load_config()
        print('  [OK]   配置       宠物「%s」 %dx%d' % (cfg.name, cfg.size, cfg.body_height))
    except Exception as e:  # noqa: BLE001
        problems += 1
        print('  [FAIL] 配置       %s' % e)
        return problems

    total = 0
    missing = []
    for key in ('idle', 'turn', 'drag', 'clicks', 'impacts', 'baifan'):
        for name in cfg.pool(key):
            total += 1
            if not cfg.anim_path(name):
                missing.append(name)
    for cat in cfg.animations.get('categories') or []:
        for name in cat.get('actions') or []:
            total += 1
            if not cfg.anim_path(name):
                missing.append(name)
    for pool in (cfg.animations.get('events') or {}).values():
        for slot in pool or []:
            for name in ([slot] if isinstance(slot, str) else list(slot)):
                total += 1
                if not cfg.anim_path(name):
                    missing.append(name)
    for s in cfg.animations.get('sleep') or []:
        for key in ('start', 'loop', 'end'):
            for name in s.get(key) or []:
                total += 1
                if not cfg.anim_path(name):
                    missing.append(name)

    if missing:
        problems += 1
        print('  [WARN] 素材       配置里 %d 个动画名，缺 %d 个文件（示例：%s）'
              % (total, len(missing), '、'.join(missing[:5])))
    else:
        print('  [OK]   素材       %d 个动画名全部有对应 webm' % total)

    # 4) 提示词：模板、技能、触发词
    from core.promptkit import PromptKit

    kit = PromptKit(cfg)
    prompt_text = kit.text()
    if prompt_text:
        print('  [OK]   提示词     组装成功 %d 字（覆写开关 %s）'
              % (len(prompt_text), '开' if cfg.prompt_overwrite_enabled else '关'))
        if not cfg.prompt_overwrite_enabled:
            print('                   提示：覆写默认关闭——装了会重置当前会话；'
                  '需要碎碎念/小功能时在 config.json 打开或用右键菜单手动装')
    else:
        problems += 1
        print('  [FAIL] 提示词     组装结果为空（检查 prompt.md）')

    skill_missing = []
    for name in cfg.prompt_skills:
        body = __import__('core.promptkit', fromlist=['load_skill_text']).load_skill_text(cfg, name)
        if not body:
            skill_missing.append(name)
    if skill_missing:
        print('  [WARN] 技能       缺 %d 个（%s）：小功能会少对应做法'
              % (len(skill_missing), '、'.join(skill_missing)))
    else:
        print('  [OK]   技能       %s 全部可读' % '、'.join(cfg.prompt_skills))

    print('  [OK]   触发词     碎碎念「%s」/ 说梦话「%s」' % (cfg.whisper_trigger, cfg.sleep_talk_trigger))
    for key, item in cfg.feature_defs.items():
        print('  [OK]   小功能     %-8s 触发词「%s」' % (item['label'], item['trigger']))

    # 5) 后端
    from core.client import BackendClient

    bcfg = cfg.plugin.get('backend') or {}
    client = BackendClient(str(bcfg.get('url') or ''), float(bcfg.get('timeout') or 15))
    if client.ping():
        print('  [OK]   后端       %s 在线' % client.url)
        info = client.probe()
        if info.get('ok'):
            print('                   工况：cnm=%d worker=%s pending=%d'
                  % (info['cnm'], info['worker'], info['pending']))
    else:
        print('  [WARN] 后端       %s 连不上（碎碎念 / 对话 / 小功能 / 工作状态联动将不可用；'
              '端口 56700 被占用时后端会静默关闭 HTTP，这是预期行为）' % client.url)
    client.close()

    print('=== 自检结束：%s ===' % ('全部通过' if problems == 0 else '%d 项需要注意' % problems))
    return 0 if problems == 0 else 1


def main() -> int:
    '''启动桌宠。'''
    if '--check' in sys.argv:
        return _check()

    # DPI 感知必须在 Tk 与窗口创建之前声明，否则大屏下位图被拉伸、角落算错
    from core.win_layer import HAS_WIN32, enable_dpi_awareness

    enable_dpi_awareness()
    if not HAS_WIN32:
        print('[dsh-pet] 本插件目前只支持 Windows（依赖分层窗口做逐像素透明）')
        return 2

    import tkinter as tk

    from core.client import BackendClient
    from core.config import load as load_config
    from core.pet_window import PetWindow
    from core.workstatus import WorkStatusProbe

    cfg = load_config()
    bcfg = cfg.plugin.get('backend') or {}
    client = BackendClient(str(bcfg.get('url') or ''), float(bcfg.get('timeout') or 15))

    # Tk 根窗口只作为「事件循环 + 菜单/气泡父窗口」，本身不显示
    root = tk.Tk()
    root.withdraw()
    root.title('dsh-pet')

    pet = PetWindow(root, cfg, client)
    pet.start()

    # 工作状态联动：后端没有事件流，只能按 worker/pending 粗粒度推断（详见 workstatus.py）
    probe: WorkStatusProbe | None = None
    if cfg.work_status_enabled:
        probe = WorkStatusProbe(client, interval=float(bcfg.get('statePollSec') or 2.0))
        probe.start()

    def poll_work() -> None:
        '''把探测到的档位喂给状态机。'''
        if probe is not None:
            state = probe.poll()
            if state is not None:
                pet.apply_work_state(state if state != 'idle' else None)
        if root.winfo_exists():
            root.after(400, poll_work)

    root.after(600, poll_work)

    print('[dsh-pet] 桌宠已启动：%s（右键菜单可用；关闭本窗口即退出）' % cfg.name)
    if client.ping():
        print('[dsh-pet] 后端在线')
        info = client.probe()
        if info.get('ok'):
            print('[dsh-pet] 后端工况：cnm=%d worker=%s pending=%d'
                  % (info['cnm'], info['worker'], info['pending']))
    else:
        print('[dsh-pet] 提示：后端网络服务未就绪，碎碎念 / 对话 / 小功能 / 工作状态联动暂不可用')
    if cfg.prompt_overwrite_enabled:
        print('[dsh-pet] 提示词覆写已开启（启动时装入，会重置当前会话）')
    else:
        print('[dsh-pet] 提示词覆写默认关闭：碎碎念用本地台词兜底；'
              '需要触发词功能请右键「装入提示词」或在 config.json 打开 overwriteEnabled')

    try:
        root.mainloop()
    finally:
        if probe is not None:
            probe.stop()
        pet.destroy()
        client.close()
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())