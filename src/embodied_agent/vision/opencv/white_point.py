# SPDX-License-Identifier: Apache-2.0
"""参照白点逐帧归一（ADR 0031 决定 4）。

台面白纸在每一帧视野内，是现成的参照白卡：每帧以画面内低 S 高 V 大面积白纸
像素估计白点增益，整帧归一到固定参照后再进 HSV 分类——相机自动曝光/白平衡
逐帧漂移、比赛现场换灯，全部在归一化空间抵消，标定采样一次长期有效
（2026-09-24 实机实测跨帧白纸 B/G/R 摆 ±10~20 DN、全帧亮度中位数 186~210，
相机曝光/增益/白平衡全 Auto，成像基准逐帧漂移——「采样后认不出」的成像层根源）。

归一仅作用于颜色分类前处理（BGR 通道增益），不触碰几何解算链；纸像素不足
（画面无大面积浅色区/帧过暗/块占满视野）时原样返回恒等，绝不硬归一。
纸像素取中位数——块顶高光斑（同低 S 高 V）面积远小于台面纸，中位数天然免疫。
"""

from __future__ import annotations

import cv2
import numpy as np

_PAPER_MAX_S = 60  # 白纸饱和上限（实机实测白纸 S<30，留边）
_PAPER_MIN_V = 200  # 白纸亮度下限（帧过暗时纸像素消失 → 恒等，交棒洗白增强链）
_PAPER_MIN_RATIO = 0.01  # 纸像素占帧比例下限（不足即恒等，绝不拿碎片当参照）
_TARGET_LUMA = 220.0  # 归一目标亮度：纸像素逐通道中位数归一到此固定参照
_GAIN_CLAMP = (0.6, 1.8)  # 增益钳制——暗场增益不过激放大噪声，亮场不过压
_DOWNSCALE = 4  # 纸像素估计在 1/4 降采样上做（6.3MP 全图通道中位数太贵）


def normalize_white_point(image: np.ndarray) -> np.ndarray:
    """整帧 BGR 白点归一：纸像素逐通道中位数 → 固定参照亮度的增益回乘。

    恒等条件（原样返回输入）：纸像素占帧比例不足 _PAPER_MIN_RATIO。
    """
    small = image[::_DOWNSCALE, ::_DOWNSCALE]
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    paper = (hsv[..., 1] < _PAPER_MAX_S) & (hsv[..., 2] > _PAPER_MIN_V)
    if paper.mean() < _PAPER_MIN_RATIO:
        return image
    medians = np.median(small[paper].astype(np.float32), axis=0)  # B,G,R 逐通道
    gains = np.clip(_TARGET_LUMA / np.maximum(medians, 1.0), *_GAIN_CLAMP)
    return np.clip(image.astype(np.float32) * gains, 0, 255).astype(np.uint8)
