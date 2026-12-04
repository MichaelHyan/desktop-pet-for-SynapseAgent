# -*- coding: utf-8 -*-
'''
JSONC 解析：剥离注释与尾逗号后交给 json.loads。
================================================================
dsh-pet 的配置是 JSONC（`//`、`/* */` 注释 + 对象/数组尾逗号），本插件要
`json.load` 一份纯 JSON，所以先把注释与尾逗号剔掉。

全程带字符串状态：注释符与逗号只有落在字符串**外面**才处理，
否则 `http://` 里的 `//` 会把后半行当成注释吃掉。

注：源码里刻意不出现反斜杠字面量（用 BACKSLASH 常量），
避免经由文本注入写入时被二次转义。
'''

from __future__ import annotations

import json
import os

BACKSLASH = chr(92)


def strip_jsonc(text: str) -> str:
    '''
    剥离 `//` 与 `/* */` 注释、以及对象/数组尾逗号。

    @param text: JSONC 原文
    @returns: 可被 json.loads 解析的文本
    '''
    out = []
    in_string = False
    quote = ''
    escaped = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == BACKSLASH:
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
        if ch in ('"', "'"):
            in_string = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1

    # 尾逗号：删除「后面只剩空白与 } 或 ]」的逗号
    chars = list(''.join(out))
    blanks = (' ', chr(9), chr(13), chr(10))
    for idx, ch in enumerate(chars):
        if ch != ',':
            continue
        j = idx + 1
        while j < len(chars) and chars[j] in blanks:
            j += 1
        if j < len(chars) and chars[j] in '}]':
            chars[idx] = ' '
    return ''.join(chars)


def loads(text: str):
    '''JSONC 文本 → Python 对象。'''
    return json.loads(strip_jsonc(text))


def load_file(path: str):
    '''读 JSONC 文件 → Python 对象；文件不存在抛 FileNotFoundError。'''
    with open(path, encoding='utf-8') as f:
        return loads(f.read())


def load_file_or_none(path: str):
    '''读 JSONC 文件；不存在或解析失败返回 None（调用方自行回落默认值）。'''
    try:
        return load_file(path)
    except FileNotFoundError:
        return None
    except Exception as e:  # 坏配置不该让插件起不来
        print('[dsh-pet] JSONC 解析失败 %s: %s' % (os.path.basename(path), e))
        return None