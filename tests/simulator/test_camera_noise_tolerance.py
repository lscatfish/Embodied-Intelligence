# SPDX-License-Identifier: Apache-2.0
"""标定噪声分级 → 世界解算精度实测（2026-09-23，e2e 业务对齐收尾）。

问题：联动 e2e 历史上吃零残差合成相机模型，「标定噪声多大时精度崩」没有
量化答案。本测试给合成标定点对的**像素观测**加先验高斯噪声（testkit
``pixel_noise_sigma``，世界真值不动——正是真机标定的观测噪声模型），分级
实测生产 ``GlobalCameraModel.calibrate`` 解出模型的世界反解误差。

锚点：实机 ``runtime_config/calibration/camera_model.json`` 重投影残差
≈1.29px（现行有效标定）；业务精度门槛 = 放置/检测 5mm（e2e 断言口径）。

口径：噪声只进标定观测；精度探针用**干净**投影相机（无噪声、同 FOV）在
锚定平面上取未参与拟合的新点投影 → 生产 ``transform`` 反解 → 与世界真值
比 mm 误差。纯数学探针，不需渲染/GPU。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from simulator.render.camera import VirtualCamera
from simulator.world.layout import default_world
from simulator.world.spring import SUCTION_REST_LENGTH

sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera_ground_truth_testkit import synthesize_ground_truth_model  # noqa: E402
from sim_world_testkit import _down_pose  # noqa: E402

_CAPTURE_Z = 0.28
_CALIB_XY = (0.30, 0.0)
_PLANE_Z = 0.03  # 块顶面（同 test_e2e_assembly 标定几何）
_ANCHOR_TOUCH_Z = _PLANE_Z + SUCTION_REST_LENGTH
# 探针点：标定网格 (±0.1) 之外的泛化位
_PROBE_OFFSETS_M = ((-0.07, 0.04), (0.0, 0.0), (0.05, -0.08), (0.08, 0.06), (-0.04, -0.05))
_BUSINESS_TOL_MM = 5.0  # 业务精度门槛（e2e 放置/检测断言口径）
# 分级：0 = 零噪声基线；1.29 = 实机现行标定残差；3.0 = 两倍实机以外的恶化域
_NOISE_LEVELS_PX = (0.0, 0.5, 1.0, 1.29, 2.0, 3.0)


def _probe_max_error_mm(sigma: float) -> tuple[float, float, float]:
    """给定像素噪声 σ：合成模型 → 干净探针反解 → 返回 (最大误差, 均值误差, 求解残差px)。"""
    world = default_world(seed=20260923)
    reference = _down_pose(_CALIB_XY[0], _CALIB_XY[1], _CAPTURE_Z)
    model = synthesize_ground_truth_model(
        world,
        reference,
        plane_z=_PLANE_Z,
        anchor_touch_z=_ANCHOR_TOUCH_Z,
        pixel_noise_sigma=sigma,
        noise_seed=20260923,
    )
    probe_camera = VirtualCamera()  # 干净探针（无噪声、FOV 同 testkit 默认实机口径）
    world.move_flange(reference)
    view = probe_camera.view_from_toolhead(world.toolhead)
    cx, cy = view.center[0], view.center[1]
    errors_mm = []
    for dx, dy in _PROBE_OFFSETS_M:
        point = (cx + dx, cy + dy, _PLANE_Z)
        u, v = probe_camera.project(view, point)
        x_mm, y_mm = model.transform(u, v, capture_pose=reference, plane_touch_z=_ANCHOR_TOUCH_Z)
        errors_mm.append(max(abs(x_mm / 1000.0 - point[0]), abs(y_mm / 1000.0 - point[1])) * 1000.0)
    return max(errors_mm), sum(errors_mm) / len(errors_mm), model.quality.reprojection_error_px


@pytest.mark.parametrize("sigma", _NOISE_LEVELS_PX)
def test_calibration_noise_world_accuracy(sigma: float) -> None:
    """各噪声级世界解算误差实测；实机残差级（≤1.29px）必须守住业务 5mm 门槛。"""
    max_err, mean_err, residual = _probe_max_error_mm(sigma)
    print(f"\n[noise] σ={sigma:.2f}px → 残差 {residual:.2f}px | 世界误差 max {max_err:.2f}mm / mean {mean_err:.2f}mm")
    if sigma <= 1.29:
        assert max_err < _BUSINESS_TOL_MM, (
            f"σ={sigma}px（实机残差域）世界误差 {max_err:.2f}mm 越业务 {_BUSINESS_TOL_MM}mm 门槛"
        )
