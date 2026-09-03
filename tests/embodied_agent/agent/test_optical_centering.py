# SPDX-License-Identifier: Apache-2.0
"""光心归中原语与服务对象单测（issue #670 期 2）：本期只落地不接线（期 5 接任务 2）。

- 纯函数 centered_capture_pose：有模型（光轴闭环对准目标）/无模型（机械偏移
  fallback）两分支、只改 xy；
- OpticalCentering.reobserve_centered：fake detect 两拍流程、移位量、零/多目标
  与无模型显式报错（不兜底）。

像素经 camera_model_testkit 的 cv2 投影 oracle 生成（中心投影口径——与生产
解算数学自洽，不复刻公式）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

import math  # noqa: E402

import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import (  # noqa: E402
    ANCHOR_PLANE_PHYS,
    ANCHOR_TOUCH,
    CUP_OFFSET,
    flange_pose,
    project,
    synthetic_model,
)

from embodied_agent.motion.optical_centering import (  # noqa: E402
    CenteringResult,
    OpticalCentering,
    OpticalCenteringError,
    centered_capture_pose,
)
from embodied_agent.vision.models import ColorCandidate  # noqa: E402


def _point_candidate(u: float, v: float, color: str = "RED") -> ColorCandidate:
    """像素点候选替身（角点空缺——本组测试只消费中心像素）。"""
    return ColorCandidate(color=color, center_px=(u, v), corners_px=(), area_px=0.0, angle_deg=None, quality=None)


MODEL = synthetic_model()


# ─── 纯函数：centered_capture_pose ───


def test_with_model_aligns_optical_axis_to_target():
    """有模型：归中位的光轴落点 = 目标世界 xy（闭环自洽），z 与姿态保持基准位族。"""
    base = flange_pose()
    target_xy_m = (0.42, -0.20)
    pose = centered_capture_pose(MODEL, base, target_xy_m, ANCHOR_TOUCH)
    assert pose.z == pytest.approx(base.z)
    assert pose.quaternion == base.quaternion
    assert pose.x != pytest.approx(base.x)  # 确实移了位
    footprint_x_mm, footprint_y_mm = MODEL.optical_footprint_xy(pose, ANCHOR_TOUCH)
    assert (footprint_x_mm / 1000.0, footprint_y_mm / 1000.0) == pytest.approx(target_xy_m, abs=1e-3)


def test_without_model_zero_offset_puts_base_above_target():
    """无模型 fallback（首次标定）：机械偏移为零时 sweep_base.xy = 目标（光轴≈吸盘中轴）。"""
    base = flange_pose(0.30, -0.25, 0.60)
    target_xy_m = (0.35, -0.28)
    pose = centered_capture_pose(None, base, target_xy_m, ANCHOR_TOUCH, camera_offset_xy_m=(0.0, 0.0))
    assert (pose.x, pose.y) == pytest.approx(target_xy_m)
    assert pose.z == pytest.approx(base.z)
    assert pose.quaternion == base.quaternion


def test_without_model_rotates_mechanical_offset_by_rz():
    """无模型 fallback：footprint = base.xy + Rz(rz)·offset（法兰系安装偏移旋到世界系）。"""
    base = flange_pose(0.30, -0.25, 0.60)
    target_xy_m = (0.35, -0.28)
    offset_m = (0.02, 0.01)
    pose = centered_capture_pose(None, base, target_xy_m, ANCHOR_TOUCH, camera_offset_xy_m=offset_m)
    rz = base.rz
    world_offset = (
        offset_m[0] * math.cos(rz) - offset_m[1] * math.sin(rz),
        offset_m[0] * math.sin(rz) + offset_m[1] * math.cos(rz),
    )
    assert (pose.x, pose.y) == pytest.approx(
        (base.x + target_xy_m[0] - (base.x + world_offset[0]), base.y + target_xy_m[1] - (base.y + world_offset[1]))
    )


# ─── 服务对象：OpticalCentering.reobserve_centered ───


class _ArmState:
    """臂位姿状态夹具：move 更新、detect 投影读取。"""

    def __init__(self, pose):
        self.pose = pose

    async def move(self, pose):
        self.pose = pose

    def detect_at(self, world_xy, plane_touch_z):
        """中心投影口径 detect fake：按当前臂位姿把固定世界目标投到像素。"""
        state = self

        async def detect(waypoint: str) -> list[ColorCandidate]:
            world = np.array([[*world_xy, plane_touch_z - CUP_OFFSET]])
            u, v = project(world, (state.pose.x, state.pose.y, state.pose.z))[0]
            return [_point_candidate(float(u), float(v))]

        return detect


@pytest.mark.asyncio
async def test_reobserve_centered_two_shot_flow():
    """两拍流程：粗拍定位 → 移位对光心 → 精拍复测；移位量与闭环对准自洽。"""
    base = flange_pose()
    target_world = (0.466, -0.244)  # testkit 合成场景的锚定块位
    arm = _ArmState(base)
    service = OpticalCentering(move=arm.move, model_provider=lambda: MODEL)
    result = await service.reobserve_centered(
        arm.detect_at(target_world, ANCHOR_TOUCH), base, plane_touch_z_m=ANCHOR_TOUCH, waypoint="obs"
    )
    assert isinstance(result, CenteringResult)
    # 精拍发生在归中位（move 只调一次），移位量 = 归中位 − 基准
    assert result.centered_pose == arm.pose
    assert result.shift_xy_m == pytest.approx((arm.pose.x - base.x, arm.pose.y - base.y))
    # 闭环：归中位的光轴落点 = 粗拍反解出的目标世界点
    footprint_x_mm, footprint_y_mm = MODEL.optical_footprint_xy(result.centered_pose, ANCHOR_TOUCH)
    assert (footprint_x_mm / 1000.0, footprint_y_mm / 1000.0) == pytest.approx(target_world, abs=1e-3)
    # 精拍检测即归中位上的目标像素（强类型候选原样携带）
    assert result.detection.center_px[0] > 0.0 and result.detection.center_px[1] > 0.0


@pytest.mark.asyncio
async def test_reobserve_rejects_zero_or_multiple_coarse_targets():
    """粗拍零/多目标：显式报错不兜底（调用方决定重拍或放弃）。"""
    arm = _ArmState(flange_pose())
    service = OpticalCentering(move=arm.move, model_provider=lambda: MODEL)

    async def zero(waypoint):
        return []

    async def multi(waypoint):
        return [_point_candidate(1.0, 1.0), _point_candidate(2.0, 2.0)]

    with pytest.raises(OpticalCenteringError, match="粗拍未检测到目标"):
        await service.reobserve_centered(zero, arm.pose, plane_touch_z_m=ANCHOR_TOUCH)
    with pytest.raises(OpticalCenteringError, match="粗拍检测到 2 个目标"):
        await service.reobserve_centered(multi, arm.pose, plane_touch_z_m=ANCHOR_TOUCH)


@pytest.mark.asyncio
async def test_reobserve_rejects_fine_shot_target_loss():
    """精拍丢目标：显式报错不静默回退（期 5 任务 2 复检语义）。"""
    base = flange_pose()
    target_world = (0.466, -0.244)
    arm = _ArmState(base)
    calls = {"n": 0}

    async def detect(waypoint):
        calls["n"] += 1
        if calls["n"] >= 2:
            return []  # 粗拍有目标、精拍丢失
        world = np.array([[*target_world, ANCHOR_PLANE_PHYS]])
        u, v = project(world, (arm.pose.x, arm.pose.y, arm.pose.z))[0]
        return [_point_candidate(float(u), float(v))]

    service = OpticalCentering(move=arm.move, model_provider=lambda: MODEL)
    with pytest.raises(OpticalCenteringError, match="精拍未检测到目标"):
        await service.reobserve_centered(detect, base, plane_touch_z_m=ANCHOR_TOUCH)


@pytest.mark.asyncio
async def test_reobserve_requires_published_model():
    """无已发布模型：显式报错（首次标定的归中走会话内 anchor fallback，不经本服务）。"""
    arm = _ArmState(flange_pose())

    async def detect(waypoint):
        return [_point_candidate(1.0, 1.0)]

    service = OpticalCentering(move=arm.move, model_provider=lambda: None)
    with pytest.raises(OpticalCenteringError, match="全局相机模型"):
        await service.reobserve_centered(detect, arm.pose, plane_touch_z_m=ANCHOR_TOUCH)
