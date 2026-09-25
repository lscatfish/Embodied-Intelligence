# SPDX-License-Identifier: Apache-2.0
"""标定链同色候选消歧原语直测（issue #1884）。

盲取 detections[0]（面积降序首者）在印刷框等大杂波同框时会选错（#1882 倾斜
e2e 实测解算偏 300mm）——select_calibration_detection 以像素先验就近取代：
扫点/自检主点先验、locate 帧间先验、无先验多检显式报错。
"""

from __future__ import annotations

import pytest

from embodied_agent.calibration.homography.capture_utils import (
    principal_point,
    select_calibration_detection,
)
from embodied_agent.calibration.homography.errors import HomographySessionError


def _det(center: tuple[float, float], area: float = 1000.0) -> dict:
    return {"center_u": center[0], "center_v": center[1], "area": area}


def test_single_candidate_passes_through():
    only = _det((120.0, 80.0))
    assert select_calibration_detection([only], image_size=(640, 480)) is only


def test_principal_prior_picks_nearest_not_largest():
    """主点先验：大杂波（印刷框，面积更大）在远处时必须输给主点附近的真块。"""
    clutter = _det((1800.0, 1500.0), area=60000.0)  # 面积大但离主点远
    block = _det((1540.0, 1030.0), area=40000.0)  # 扫点构造保证在主点附近
    assert select_calibration_detection([clutter, block], image_size=(3072, 2048)) is block


def test_principal_point_derivation():
    assert principal_point((3072, 2048)) == (1536.0, 1024.0)


def test_frame_prior_overrides_principal():
    """locate 帧间先验：以上一帧块像素位置为准（块可能不在主点）。"""
    prev_pos = _det((400.0, 300.0))
    moved = _det((412.0, 305.0), area=100.0)  # 上一帧附近的真块（小）
    far = _det((1536.0, 1024.0), area=99999.0)  # 主点处的大杂波
    assert select_calibration_detection([far, moved], pixel_prior=(400.0, 300.0)) is moved
    assert prev_pos is not None  # prev_pos 仅示意上一帧位置


def test_multi_detection_without_any_prior_raises():
    """首帧多检且无先验：显式报错（对齐归中「期望唯一」语义），不赌面积序。"""
    with pytest.raises(HomographySessionError, match="无像素先验"):
        select_calibration_detection([_det((1.0, 1.0)), _det((2.0, 2.0))], stage="归中定位")
