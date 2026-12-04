# -*- coding: utf-8 -*-
'''
右键菜单树：由动画池推导「动作」层级。
================================================================
对应 dsh-pet 的 src/shared/menu/tree.ts 的 buildMenuTree()：

  一级「动作」→ 二级分类 → 三级动画名

二级分类的顺序与上游一致：
  待机 → 转向 → 拖拽 → 点击回应 → 移动 → 随机动作分类… → 事件（数组槽位展平）

与上游的差异（都在本插件里标注）：
  * 不生成「显示位置」子菜单：本插件只有一个呈现面（桌面分层窗口），
    没有 web / desktop / both / none 四态可切。
  * 不生成「更多」：没有第三方菜单项注册表可读。
  * 「余额档位 / 碎碎念 / 工作状态」这些事件分类照样列出，方便手动点播预览。
'''

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .pickers import slot_names

#: 事件名 → 菜单里的分类标签（无映射时用事件名本身）
_EVENT_LABELS: Dict[str, str] = {
    'balance': '余额档位',
    'whisper': '碎碎念',
    'workStatus': '工作状态',
}


class MenuGroup:
    '''一个二级分类：标签 + 若干动画名。'''

    def __init__(self, label: str, names: List[str]) -> None:
        self.label = label
        self.names = names


def build_tree(animations: Dict[str, Any]) -> List[MenuGroup]:
    '''
    由成品 animations 配置推导二级分类列表。

    @param animations: PetConfig.animations
    @returns: 分类列表；空池与空分类自动省略
    '''
    groups: List[MenuGroup] = []

    pools = (
        ('待机', animations.get('idle') or []),
        ('转向', animations.get('turn') or []),
        ('拖拽', animations.get('drag') or []),
        ('点击回应', animations.get('clicks') or []),
        ('移动', [a.get('name') for a in (animations.get('moves') or {}).get('actions') or [] if a.get('name')]),
    )
    for label, pool in pools:
        names = [n for n in pool if isinstance(n, str) and n]
        if names:
            groups.append(MenuGroup(label, names))

    for cat in animations.get('categories') or []:
        names = [n for n in cat.get('actions') or [] if isinstance(n, str) and n]
        if names:
            groups.append(MenuGroup(str(cat.get('id') or '动作'), names))

    events = animations.get('events') or {}
    for key, pool in events.items():
        names: List[str] = []
        for slot in pool or []:
            names.extend(slot_names(slot))
        if names:
            groups.append(MenuGroup(_EVENT_LABELS.get(key, str(key)), names))

    return groups


def all_animation_names(animations: Dict[str, Any]) -> List[str]:
    '''
    该条目可点播的全部动画名（去重、保持首次出现顺序）。

    等价于上游 host/anim.ts 的 animationNames()：菜单池 ∪ 玩法自带动画。
    用于「点播前校验名字」，避免点了菜单却 404。
    '''
    out: List[str] = []
    for group in build_tree(animations):
        for name in group.names:
            if name not in out:
                out.append(name)
    for name in animations.get('baifan') or []:
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return out


def animatable_actions(animations: Dict[str, Any], limit: int = 0) -> List[str]:
    '''
    对话动作联动可用的动作清单。

    与上游一致：只取 categories 下的动作（待机 / 转向 / 事件动画不在其中），
    因为这些才适合「按语境表演」。
    @param limit: > 0 时只取前 N 个（控制提示词长度）
    '''
    names: List[str] = []
    for cat in animations.get('categories') or []:
        for name in cat.get('actions') or []:
            if isinstance(name, str) and name and name not in names:
                names.append(name)
    if limit and limit > 0:
        return names[:limit]
    return names


def no_mirror_force_left(animations: Dict[str, Any], anim: str) -> bool:
    '''该动画是否属于 noMirror 分类（文字类）：朝右镜像会颠倒，点播前强制朝左。'''
    for cat in animations.get('categories') or []:
        if cat.get('noMirror') is True and anim in (cat.get('actions') or []):
            return True
    return False