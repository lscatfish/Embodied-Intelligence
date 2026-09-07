# SPDX-License-Identifier: Apache-2.0
"""方块顶面规格（#1812）：唯一实现 `block_edge_m(color)`。

顶面边长单一数据源：托盘六色（红橙黄绿蓝紫）30mm、青/粉/棕 28mm（#1812
定稿，数值与仿真世界实体 #1421 一致）。消费方（detector 面积归一化、
simulator 方块边长、GUI 颜色目录展示、OpenCV 后端面积估高
`vision/opencv/backend.py` 按色取值，总评审修复）一律经本函数取，
不得各自复制数值表。

颜色输入经 `robot_protocol.colors` 归一化（中文/中文别名「红色」式/英文
大小写均可）；未知颜色抛 ValueError（不静默回退、不猜默认值）。

顶面规格不等于方块高度：高度是可标定/可配置参数（#1330/#1422），不在此表。
"""

from __future__ import annotations

from robot_protocol.colors import BLOCK_ONLY_COLORS, TRAY_COLORS_EN, to_en

# 顶面边长（米）：六色 0.030、青/粉/棕 0.028。由中立词表分域派生，
# 新增颜色未入表即 KeyError（经 block_edge_m 转 ValueError），不静默回退。
_BLOCK_EDGE_M: dict[str, float] = {en: 0.030 for en in TRAY_COLORS_EN}
_BLOCK_EDGE_M.update({en: 0.028 for en in BLOCK_ONLY_COLORS})


def block_edge_m(color: str) -> float:
    """按颜色返回方块顶面边长（米）。颜色先经 colors 归一化，未知颜色 ValueError。

    >>> block_edge_m("红")  # 中文
    0.03
    >>> block_edge_m("青色")  # 中文别名
    0.028
    >>> block_edge_m("pink")  # 英文小写
    0.028
    """
    color_en = to_en(color)
    try:
        return _BLOCK_EDGE_M[color_en]
    except KeyError:
        raise ValueError(f"未知方块颜色: {color}") from None
