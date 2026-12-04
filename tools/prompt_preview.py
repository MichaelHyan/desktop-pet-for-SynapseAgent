# -*- coding: utf-8 -*-
'''
预览组装后的统一提示词，并检查占位符是否都被替换。
================================================================
用法：
    python tools/prompt_preview.py            # 打印全文
    python tools/prompt_preview.py --head 40  # 只看前 40 行

会断言：所有 {{...}} 占位符都已被替换、技能正文确实嵌进来了。
'''

import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

#: 模板里的占位符形态
_TOKEN_RE = re.compile(r'\{\{[A-Z_]+\}\}')


def main():
    head_only = 0
    if '--head' in sys.argv:
        i = sys.argv.index('--head')
        if i + 1 < len(sys.argv):
            head_only = int(sys.argv[i + 1])

    from core.config import load as load_config
    from core.promptkit import PromptKit, build_skills_block

    cfg = load_config()
    kit = PromptKit(cfg)
    text = kit.text()

    print('=== 提示词组装检查 ===')
    print('  总长度：%d 字' % len(text))

    leftover = _TOKEN_RE.findall(text)
    if leftover:
        print('  [FAIL] 仍有未替换的占位符：%s' % '、'.join(sorted(set(leftover))))
        return 1
    print('  [OK]   所有占位符均已替换')

    for token, label in (
        ('（碎碎念）', '碎碎念触发词'),
        ('（说梦话）', '说梦话触发词'),
        ('（天气 城市）', '天气规程'),
        ('（黄历）', '黄历规程'),
        ('[[anim:', '动作标记约定'),
        ('[[meme:', '配图标记约定'),
        ('wttr.in', '天气技能正文'),
        ('huangli.com', '黄历技能正文'),
    ):
        if token not in text:
            print('  [FAIL] 缺少：%s（%s）' % (label, token))
            return 1
        print('  [OK]   含 %s' % label)

    skills = build_skills_block(cfg)
    print('  [OK]   技能段落 %d 字' % len(skills))

    print('=== 全文 ===')
    lines = text.splitlines()
    show = lines[:head_only] if head_only > 0 else lines
    for line in show:
        print(line)
    if head_only > 0 and len(lines) > head_only:
        print('...（共 %d 行，省略 %d 行）' % (len(lines), len(lines) - head_only))
    return 0


if __name__ == '__main__':
    sys.exit(main())