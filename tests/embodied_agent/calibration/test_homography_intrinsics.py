# SPDX-License-Identifier: Apache-2.0
"""有效焦距自动估计编排测试（issue #1811）：finish 估计闸 + renormalize 发布 +
失败留旧。会话装配/检测替身复用 test_homography_sweep（同目录共享），估计数学
与等价重参数化在 tests/embodied_agent/camera/test_camera_intrinsics.py L0 锁定。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

# tests/vision 目录入 sys.path（camera_model_testkit / color_testkit 共享符号）
# + 同目录 sweep 装配复用（FakeDetection / _make_service / _run_to_review）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import FOCAL, synthetic_model  # noqa: E402
from color_testkit import EN_RED  # noqa: E402
from test_homography_sweep import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    FakeDetection,
    FakeRobot,
    _config,
    _make_service,
    _run_to_review,
)

from embodied_agent.calibration.homography.sweep import HomographySessionError  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402


async def _run_to_review_with_shape(service, *, shape_name: str, grid_step_mm: float = 150.0) -> int:
    """按指定形状推进到 review（start → locate → 逐点扫完），返回总点数。"""
    start = await service.start(
        waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=grid_step_mm, shape_name=shape_name
    )
    for _ in range(10):
        result = await service.confirm_step("locate")
        if result.get("done"):
            break
    else:
        raise AssertionError("locate 未在预期轮数内完成")
    for _ in range(start["total_points"]):
        result = await service.confirm_step("sweep")
        if result["phase"] == "review":
            break
    return start["total_points"]


@pytest.mark.asyncio
async def test_finish_publishes_estimated_focal_with_diagnostics(tmp_path):
    """估计通过（错先验 0.7×）：finish 返回诊断（estimated），模型 renormalize 到
    估计焦距（≈真值，非先验），store 诊断与模型一次写入；等价重参数化不伤求解
    质量（重投影仍亚像素）。"""
    service, _robot, store = _make_service(
        tmp_path, config=_config(image_dir=str(tmp_path), camera_focal_px=FOCAL * 0.7)
    )
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    estimate = finish["intrinsics_estimate"]
    assert estimate["status"] == "estimated"
    assert estimate["normalization_focal_px"] == pytest.approx(FOCAL * 0.7)
    assert estimate["estimated_focal_px"] == pytest.approx(FOCAL, rel=2e-3)
    assert estimate["point_count"] == 27
    assert finish["reprojection_error_px"] < 0.5
    stored = store.load()
    assert stored is not None
    # 模型焦距 = 估计值（非先验）：发布链真用了估计，不回填配置先验
    assert stored.model.focal_px == pytest.approx(FOCAL, rel=2e-3)
    assert stored.model.focal_px != pytest.approx(FOCAL * 0.7)
    assert stored.intrinsics_estimate is not None
    assert stored.intrinsics_estimate.status == "estimated"


@pytest.mark.asyncio
async def test_finish_prior_change_keeps_published_model_untouched(tmp_path):
    """验收锚点（issue #1811）：归一化先验在配置提交（换内存）后只影响下一次
    求解——已发布模型、指纹与诊断不变（config 读取只发生在 finish 求解入口）。"""
    config = _config(image_dir=str(tmp_path))
    service, _robot, store = _make_service(tmp_path, config=config)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    published = store.load()
    assert published is not None
    config.camera_focal_px = FOCAL * 2.0  # 模拟设置提交后的换内存（live 组语义）
    reloaded = store.load()
    assert reloaded.fingerprint == published.fingerprint
    assert reloaded.content_sha256 == published.content_sha256
    assert reloaded.intrinsics_estimate == published.intrinsics_estimate
    assert reloaded.model.focal_px == published.model.focal_px


@pytest.mark.asyncio
async def test_finish_unobservable_keeps_existing_model_and_session(tmp_path):
    """估计不可辨识（每档 6 点 confirmed，不足以留出验证）：finish 显式拒绝发布、
    保留现有已发布模型（指纹不变）与会话（review 相位保留重扫入口）；不把先验
    伪装成估计值发布。issue #1820 起不再提供 <8 点形状，用 ring8 会话每档剔除 2 点
    构造（exclude 旁路，同 test_finish_tier_point_insufficiency 手法）——扫点失败/
    人工剔除仍可让某档 confirmed 掉到 6~7 点，finish 闸必须继续兜住。"""
    service, _robot, store = _make_service(tmp_path)
    old = store.publish(synthetic_model())
    total = await _run_to_review_with_shape(service, shape_name="ring8")
    assert total == 24  # 3 档 × 8 点
    # 每档剔除 2 点 → 每档 6 点 confirmed（≥ _collect_tiers 的 6 点下限，但 < 留出下限 8）
    for idx in (0, 1, 8, 9, 16, 17):
        service.exclude(idx)
    with pytest.raises(HomographySessionError, match="有效焦距估计未通过") as exc_info:
        await service.confirm_step("review")
    assert "不足以分层留出" in str(exc_info.value)
    # 旧模型原样保留（指纹逐位不变）；会话仍在 review（复核/重扫入口不丢）
    kept = store.load()
    assert kept is not None
    assert kept.fingerprint == old.fingerprint
    assert kept.model.focal_px == old.model.focal_px
    assert kept.model.focal_px == pytest.approx(FOCAL)  # synthetic_model 用真值焦距
    assert service.session_view()["phase"] == "review"


@pytest.mark.asyncio
async def test_finish_zero_distortion_gate_still_estimates_focal(tmp_path):
    """畸变可辨识性闸收缩为零畸变后，估计在零畸变候选上继续工作（子集拟合不再
    解畸变）：gated=True 与 estimated 并存，估计值恢复真值。"""
    robot = FakeRobot(SWEEP_ANCHOR_POSE)
    service, _r, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot, distortion=np.zeros(4)))
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["distortion_gated"] is True
    assert finish["intrinsics_estimate"]["status"] == "estimated"
    assert finish["intrinsics_estimate"]["estimated_focal_px"] == pytest.approx(FOCAL, rel=2e-3)
    stored = store.load()
    assert stored is not None
    assert stored.model.distortion == (0.0, 0.0, 0.0, 0.0)
    assert stored.model.focal_px == pytest.approx(FOCAL, rel=2e-3)
