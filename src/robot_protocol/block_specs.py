# SPDX-License-Identifier: Apache-2.0
"""物块规格类型表：颜色 → 顶面边长（issue #1332 / ADR 0029）。

总决赛九个物块的顶面规格由颜色类型表静态确定：红/橙/黄/绿/蓝/紫为
30mm，青/粉/棕为 28mm。规格只表示顶面平面尺寸，不包含、也不继承任何
物块实际高度——高度是实例独立属性，只能由当前实例的双目/多目观测得到
（ADR 0030）。视觉面积只做规格一致性校验，不决定规格，更不参与高度求解。

纯常量 + 纯函数（ADR 0017 底座约束）；颜色词表见本包 `colors`。
"""

from __future__ import annotations

from robot_protocol.colors import ZH_TO_EN, to_zh

# 规格（米）与规格表：中文色名 → 顶面边长 mm。单一事实来源，运行时不得
# 由单帧面积改写（规格静态度，issue #1332 决议 3）。
_TOP_SIZE_MM: dict[str, float] = {
    "红": 30.0,
    "橙": 30.0,
    "黄": 30.0,
    "绿": 30.0,
    "蓝": 30.0,
    "紫": 30.0,
    "青": 28.0,
    "粉": 28.0,
    "棕": 28.0,
}

# 已知规格集合的英文色名形态（检测后端路由用）
EN_TOP_SIZE_MM: dict[str, float] = {ZH_TO_EN[zh]: size for zh, size in _TOP_SIZE_MM.items()}


def top_size_mm_for(color: str) -> float:
    """按颜色查顶面边长（mm）。接受中文（红/红色）或英文（RED/red）。

    未知颜色抛 ValueError——规格由类型表静态确定，不允许猜测或回退默认值
    （回退默认规格会静默制造 30/28mm 之外的第三种物块，issue #1332 决议 4）。
    """
    zh = to_zh(color)
    size = _TOP_SIZE_MM.get(zh)
    if size is None:
        raise ValueError(f"颜色 {color!r} 不在规格类型表中（九色：红橙黄绿蓝紫 30mm，青粉棕 28mm）")
    return size


__all__ = ["EN_TOP_SIZE_MM", "top_size_mm_for"]
