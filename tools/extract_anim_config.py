# -*- coding: utf-8 -*-
'''
从 dsh-pet 的 config.jsonc 提取动画配置 → animations.json
==========================================================
dsh-pet 的配置是 JSONC（带注释与尾逗号），而本插件要一份能直接 json.load 的
纯 JSON。与其手抄（容易抄错动画名），不如用脚本按语法规则剥离注释与尾逗号，
再 json.loads 整体解析，最后只挑出本插件用得到的键。

保留的键：
  whisperPrompt / sleepRefuseTexts / sleepStartTexts / sleepEndTexts /
  workStatusTexts / animationWeights / animations / memes / eventsRefreshSec

用法：
    python tools/extract_anim_config.py [源 config.jsonc] [输出 animations.json]
'''
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

KEEP_KEYS = (
    'whisperPrompt',
    'sleepRefuseTexts',
    'sleepStartTexts',
    'sleepEndTexts',
    'workStatusTexts',
    'animationWeights',
    'animations',
    'memes',
    'eventsRefreshSec',
)


def strip_jsonc(text):
    '''
    剥离 // 与 /* */ 注释、以及对象/数组尾逗号，返回可被 json.loads 解析的文本。

    全程带字符串状态：注释符与逗号只有落在字符串**外面**才处理，
    否则 http:// 里的 // 会把后半行当成注释吃掉。
    '''
    out = []            # 输出字符
    in_string = False
    quote = ''          # 当前字符串的引号类型
    escaped = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == quote:
                in_string = False
            i += 1
            continue
        # 非字符串态：先判注释
        if ch == '/' and i + 1 < n and text[i + 1] == '/':
            while i < n and text[i] != '\n':
                i += 1
            continue
        if ch == '/' and i + 1 < n and text[i + 1] == '*':
            i += 2
            while i + 1 < n and not (text[i] == '*' and text[i + 1] == '/'):
                i += 1
            i += 2
            continue
        if ch in '"\'':
            in_string = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1

    # 尾逗号：删除「后面只剩空白与 } 或 ] 」的逗号（此时已无字符串态，直接扫）
    cleaned = ''.join(out)
    chars = list(cleaned)
    for idx, ch in enumerate(chars):
        if ch != ',':
            continue
        j = idx + 1
        while j < len(chars) and chars[j] in ' \t\r\n':
            j += 1
        if j < len(chars) and chars[j] in '}]':
            chars[idx] = ' '
    return ''.join(chars)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE_DIR, 'assets', 'config.jsonc')
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(BASE_DIR, 'animations.json')
    with open(src, encoding='utf-8') as f:
        raw = f.read()
    data = json.loads(strip_jsonc(raw))
    kept = {k: data[k] for k in KEEP_KEYS if k in data}
    missing = [k for k in KEEP_KEYS if k not in data]
    with open(dst, 'w', encoding='utf-8') as f:
        json.dump(kept, f, ensure_ascii=False, indent=2)
    print('[extract] 源: %s' % src)
    print('[extract] 输出: %s' % dst)
    print('[extract] 保留键: %s' % ', '.join(sorted(kept)))
    if missing:
        print('[extract] 源中缺失: %s' % ', '.join(missing))
    anims = kept.get('animations', {})
    pools = 0
    for key in ('idle', 'turn', 'drag', 'clicks', 'impacts', 'baifan'):
        pools += len(anims.get(key) or [])
    for cat in anims.get('categories') or []:
        pools += len(cat.get('actions') or [])
    for ev in (anims.get('events') or {}).values():
        for slot in ev or []:
            pools += 1 if isinstance(slot, str) else len(slot)
    print('[extract] 动画名条目数: %d' % pools)


if __name__ == '__main__':
    main()