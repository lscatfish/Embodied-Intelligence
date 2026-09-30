# SPDX-License-Identifier: Apache-2.0
"""落槽复检已知平面（L2）：红块表观面积亏蚀 → 估高失真 → 视差污染复现 + 修复契约。

2026-09-25 真机补偿轮事故（issue 见 devlog）：红块顶反光斑驳 → 生产掩码 ~30%
缩水 → 面积口径逐检测估高偏低 ~54mm → 偏轴视差把 XY 解算推开（复检粗/精拍对
同一静止块差 8.4mm）。链路同构复现：合成帧（30mm 红顶四周受光变暗、中心
25.1mm 亮核 = 掩码 70%——真机梯度拓扑，矩形度 1.0 过形状门）→ 生产检测 →
生产解算 → 生产 measure_placement，对世界真值断言。

修复契约：落槽块顶高度物理已知（槽底存档 + 块高），复检解算平面用已知平面
而非逐检测估高——掩码亏蚀只脏 z 通道，XY 不再吃视差。
"""

from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np
import pytest

pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    HEIGHT,
    WIDTH,
    ScriptedFrameSource,
    build_backend,
    consistent_detection,
    flange_pose,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

# 锚定台面口径平面常数（与 test_surface_detection 同款）：块高 30mm、托盘厚 50mm
TABLE_TOUCH = ANCHOR_TOUCH - 0.03
SLOT_TOUCH = TABLE_TOUCH + 0.05
BLOCK_HEIGHT = ANCHOR_TOUCH - TABLE_TOUCH
SLOT_BLOCK_TOP_TOUCH = SLOT_TOUCH + BLOCK_HEIGHT  # 落槽块顶（法兰接触高度）

# 块世界位（真值）：光轴落点 +70mm 偏轴——视差误差 ∝ 偏轴距离，故意放大量级
_BLOCK_WORLD = (0.47, -0.20)
# 掩码面积亏蚀 30%（真机红块事故实测缩水量）：亮核边长 = 30mm × √0.7 ≈ 25.1mm
_CORE_RATIO = math.sqrt(0.7)
# 暗红底 BGR：V=90 低于红窗 V 下限 100（受光变暗，非 S 崩塌——泛白档不接）
_DARK_RED_BGR = (0, 0, 90)
_BRIGHT_RED_BGR = (0, 0, 220)
# 修复契约门：复检解算 xy vs 世界真值
_SOLVE_TOLERANCE_M = 0.001


def _draw_thinned_block_image() -> tuple[np.ndarray, dict]:
    """合成帧：30mm 方块顶面全幅暗红 + 中心 25.1mm 亮核（掩码 70%）。

    返回 (帧, 全幅真值检测 dict)——真值检测由投影 oracle 生成（30mm 全幅四角
    像素），供测试对照断言；亮核角点经同 oracle 缩放比换算绘制。
    """
    truth = consistent_detection(_BLOCK_WORLD, plane_touch_z=SLOT_BLOCK_TOP_TOUCH)
    center_u, center_v = truth["center_u"], truth["center_v"]
    corners = np.asarray(truth["corners_px"], dtype=np.float64)
    core = (corners - (center_u, center_v)) * _CORE_RATIO + (center_u, center_v)

    img = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    cv2.fillPoly(img, [np.round(corners).astype(np.int32)], _DARK_RED_BGR)
    cv2.fillPoly(img, [np.round(core).astype(np.int32)], _BRIGHT_RED_BGR)
    return img, truth


@pytest.fixture
def recheck_backend(tmp_path):
    """合成模型 + 隔离颜色档案（默认阈值路径）+ 脚本采图的组装束。"""
    frame_source = ScriptedFrameSource([_draw_thinned_block_image()[0]], Path(tmp_path))
    _store, backend, _archives = build_backend(
        tmp_path,
        image_dir=str(tmp_path),
        color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        frame_source=frame_source,
    )
    return backend


class TestRecheckKnownPlane:
    @pytest.mark.asyncio
    async def test_thinned_mask_recheck_xy_stays_on_truth(self, recheck_backend):
        """掩码亏蚀 30% 时落槽复检解算 xy 必须仍在真值 ≤1mm（已知平面修复契约）。

        修复前（逐检测估高平面）实测：z 解算 ≈ 真平面 −76mm，xy 沿偏轴方向被
        视差推开 ~13mm——见 docs/devlog/2026-09/test-runs/红块视差复现-修复前.md。"""
        backend = recheck_backend
        service = VisionService(None, backend)
        measurement = await service.measure_placement(
            EN_RED, flange_pose(), waypoint=TARGET_AREA_OBS, expected_xy=_BLOCK_WORLD
        )
        assert measurement.failure is None, f"掩码亏蚀块复检失败 {measurement.failure}"
        measured = measurement.measured
        dev = math.hypot(measured.x - _BLOCK_WORLD[0], measured.y - _BLOCK_WORLD[1])
        print(
            f"[复检视差] 测得 ({measured.x:.4f},{measured.y:.4f}) z={measured.z:.4f}"
            f" 真值 {_BLOCK_WORLD} 平面 {SLOT_BLOCK_TOP_TOUCH:.3f} 偏差 {dev * 1000:.2f}mm"
        )
        assert dev <= _SOLVE_TOLERANCE_M, (
            f"掩码亏蚀 30% 下复检解算偏差 {dev * 1000:.2f}mm > {_SOLVE_TOLERANCE_M * 1000:.0f}mm"
            f"（测得 ({measured.x:.4f},{measured.y:.4f}) z={measured.z:.4f} vs 真值 {_BLOCK_WORLD}"
            f" 平面 {SLOT_BLOCK_TOP_TOUCH:.3f}——估高失真经视差漏进 xy）"
        )
