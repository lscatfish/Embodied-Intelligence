# SPDX-License-Identifier: Apache-2.0
"""光照自适应预处理：低饱和（gamma 洗白）场景的 S 通道增强。

VM 相机的 gamma 矫正会把暗色饱和度洗没（issue #141 现场实测：绿托盘 S=17、
绿物块 S=61、紫托盘 S=53），默认阈值（S≥80/100）在这类图上大面积失效。
此处仅作用于**默认阈值路径**（未标定兜底检测与标定页找候选）：颜色档案的
采样与检测仍在原图域——02 真机图实测档案路径已 6/6 全中，增强反而会破坏
既有档案的 S 值域。全管线统一增强（含灰世界 AWB 色温校正）是 issue #155 的范畴。
"""

from __future__ import annotations

import cv2
import numpy as np

# S 通道增强倍数：洗白场景暗色 S≈17~60，×5 后越过默认阈值 S≥80，白纸 S≈2 → 10 仍安全
_S_BOOST_FACTOR = 5.0
# 洗白判据：全局 S 的 p99 低于此值视为 gamma 洗白场景。
# 实测：02 真机图与 issue141 现场图 p99(S)≈39~129（洗白），01/full 早期未洗白图 ≈206~211
_WASHED_P99_S = 150.0
# 洗白场景金属面斑驳导致掩码碎裂（托盘区域覆盖率仅 39%），默认 5×5 闭运算接不住，
# 增强激活时换大核。实测：15×15 闭合后矩形度 0.746 仍差一丝不过方块约束，
# 21×21 → 0.784 稳过，顶部金属框小噪声也一并被合并消除（issue #141 现场图实测）
BOOSTED_CLOSE_KERNEL = 21


def boost_saturation_if_washed(image: np.ndarray) -> tuple[np.ndarray, bool]:
    """全局 S 的 p99 低于阈值视为洗白场景：S 通道 ×5 增强（H/V 不动）。

    返回 (图像, 是否增强)。正常光照图原样返回，不改变任何行为。
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    # 降采样统计，6.3MP 全图 percentile 太贵
    if np.percentile(hsv[::4, ::4, 1], 99) >= _WASHED_P99_S:
        return image, False
    boosted = hsv.astype(np.float32)
    boosted[:, :, 1] = np.clip(boosted[:, :, 1] * _S_BOOST_FACTOR, 0, 255)
    return cv2.cvtColor(boosted.astype(np.uint8), cv2.COLOR_HSV2BGR), True
