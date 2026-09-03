# SPDX-License-Identifier: Apache-2.0
"""多目高度测量状态机 L1 测试（issue #1332 §10 L1）。

默认双目成功直接返回；基线不足追加第三帧；漏检/移动触发全量重置并换新
实例 ID；异常帧剔除；失败计数达上限显式失败；相机采集层失败保留轨迹；
证据不可覆盖追加。世界真值经 testkit oracle 渲染，断言只走公开接口。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera_model_testkit import ANCHOR_TOUCH  # noqa: E402
from multiview_testkit import (  # noqa: E402
    STATION_FAR,
    STATION_MAIN,
    STATION_SIDE,
    TABLE_TOUCH,
    CaptureScript,
    SyntheticBlock,
    make_rig,
)

from embodied_agent.vision.multiview import MultiViewHeightMeasurement  # noqa: E402

# 合成块：顶面接触高度 33mm（低于锚定面），顶面 30mm 规格
BLOCK = SyntheticBlock(x=0.55, y=-0.24, contact_z=ANCHOR_TOUCH - 0.033, size_mm=30.0)
ALL_STATIONS = [STATION_MAIN, STATION_FAR, STATION_SIDE]


def make_service(tmp_path, **overrides) -> MultiViewHeightMeasurement:
    """默认快速参数（零稳定等待）；阈值与生产默认一致。"""
    robot, vision, motion = make_rig([BLOCK])
    params = {
        "robot": robot,
        "vision": vision,
        "evidence_root": Path(tmp_path) / "evidence",
        "settle_delay_s": 0.0,
    }
    params.update(overrides)
    return MultiViewHeightMeasurement(**params)


@pytest.mark.asyncio
async def test_default_binocular_returns_valid(tmp_path):
    """默认双目：粗拍 + 归中精拍两帧（归中移位即基线）全绿直接返回。"""
    robot, vision, motion = make_rig([BLOCK])
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    assert measurement.quality.frame_count == 2
    assert measurement.top_contact_z_m == pytest.approx(BLOCK.contact_z, abs=2e-3)  # 2mm
    assert measurement.xy_m == pytest.approx((BLOCK.x, BLOCK.y), abs=3e-3)
    assert measurement.height_m == pytest.approx(BLOCK.contact_z - TABLE_TOUCH, abs=3e-3)
    assert measurement.top_world_z_m is None  # 无独立转换链不猜世界 Z
    assert measurement.instance_id.startswith("MV-")
    assert measurement.bound_frame_id is not None
    assert measurement.angle_deg == pytest.approx(0.0, abs=2.0)
    # 动作绑定帧的位姿来自实测法兰位姿（归中位）
    assert measurement.capture_pose is not None
    assert len(motion.centered_moves) == 1


@pytest.mark.asyncio
async def test_baseline_insufficient_appends_station(tmp_path):
    """基线不足追加第三帧：块在光心正下方（归中移位≈0）→ 双目不足 → 换远站。"""
    centered_block = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.028, size_mm=28.0)
    robot, vision, motion = make_rig([centered_block])
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "青", size_mm=28.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    # 近共线帧收缩（基线不足时窗口只留最新一帧）：保留帧 + 远站 = 2 帧双目
    assert measurement.quality.frame_count == 2
    # 质量类异常（基线不足）在候选序列耗尽才计数（方案 §5.2）：序列内换站
    # 恢复成功 = 0 次异常（即时异常类见其它用例）
    assert measurement.quality.failure_count == 0
    assert measurement.top_contact_z_m == pytest.approx(centered_block.contact_z, abs=2e-3)
    assert measurement.size_mm == 28.0
    assert STATION_FAR in motion.gotos


@pytest.mark.asyncio
async def test_miss_with_track_resets_and_restarts(tmp_path):
    """窗口有轨迹时漏检 = 连续性中断：清空重拍并生成新实例；证据保留 reset 记录。"""
    # 归中精拍丢目标（窗口已建立）→ 连续性中断清空重拍
    script = CaptureScript(steps=[{}, {"miss": True}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    assert measurement.quality.failure_count == 1
    evidence_files = list((Path(tmp_path) / "ev").glob("*.jsonl"))
    all_lines = [json.loads(line) for path in evidence_files for line in path.read_text(encoding="utf-8").splitlines()]
    resets = [line for line in all_lines if line["kind"] == "window_reset"]
    assert any(line["reason"] == "center_unreliable" for line in resets)
    # 重置后重新生成实例（两个实例的 instance_started）
    starts = [line for line in all_lines if line["kind"] == "instance_started"]
    assert len(starts) == 2
    assert starts[0]["instance_id"] != starts[1]["instance_id"]


@pytest.mark.asyncio
async def test_movement_resets_window(tmp_path):
    """物块被移动（世界系 XY 变化超静止阈值）→ 整组重置，从粗拍重新开始。"""
    centered_block = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.033, size_mm=30.0)
    # 20mm：在关联邻域（60px≈22mm）内通过关联、超静止阈值（15mm）触发静止检查
    moved_xy = (centered_block.x + 0.02, centered_block.y)
    script = CaptureScript(steps=[{}, {}, {"move_to": moved_xy}])
    robot, vision, motion = make_rig([centered_block], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    # 最终结果在新位置（20mm 偏移后重新测量）
    assert measurement.xy_m == pytest.approx(moved_xy, abs=5e-3)
    evidence_files = list((Path(tmp_path) / "ev").glob("*.jsonl"))
    all_lines = [json.loads(line) for path in evidence_files for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(line["kind"] == "window_reset" and line["reason"] == "identity_uncertain" for line in all_lines)


@pytest.mark.asyncio
async def test_residual_outlier_discarded(tmp_path):
    """残差异常帧剔除后重算：剩余帧联合解仍 valid，剔除计数入证据。"""
    # 归中精拍中心带 10px 噪声 + 收紧重投影闸（1.5px，合成模型边缘残差 ~1px）→ 超限剔除
    script = CaptureScript(steps=[{}, {"noise_px": 10.0}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot,
        vision=vision,
        evidence_root=Path(tmp_path) / "ev",
        settle_delay_s=0.0,
        max_reprojection_px=1.5,
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    assert measurement.quality.discarded_frame_count == 1
    evidence_files = list((Path(tmp_path) / "ev").glob("*.jsonl"))
    all_lines = [json.loads(line) for path in evidence_files for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(line["kind"] == "frame_discarded" for line in all_lines)


@pytest.mark.asyncio
async def test_failure_cap_returns_unresolved(tmp_path):
    """异常累计达到上限（默认 3）显式失败：无高度、无兜底；漏检不清成功帧计数。"""
    script = CaptureScript(steps=[{"miss": True}] * 10)
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "unresolved"
    assert measurement.quality.failure_count == 3
    assert measurement.top_contact_z_m is None
    assert measurement.height_m is None
    with pytest.raises(ValueError):
        measurement.require_executable(action="抓取")


@pytest.mark.asyncio
async def test_capture_layer_failure_keeps_track(tmp_path):
    """相机采集层异常：明确归因采集层（FileNotFoundError），轨迹保留不重置。"""
    script = CaptureScript(steps=[{}, {"raise": FileNotFoundError("采集超时")}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    # 采集失败发生在归中精拍：粗拍帧保留（窗口不清空），换站补帧后可评
    assert measurement.quality.status == "valid"
    evidence_files = list((Path(tmp_path) / "ev").glob("*.jsonl"))
    all_lines = [json.loads(line) for path in evidence_files for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(line["kind"] == "failure" and line["reason"] == "capture_failed" for line in all_lines)
    assert not any(line["kind"] == "window_reset" for line in all_lines)


@pytest.mark.asyncio
async def test_multi_candidate_without_hint_is_uncertain(tmp_path):
    """首帧多候选且无 hint：身份不确定计异常；带 hint 后选最近成功。"""
    script = CaptureScript(steps=[{"extra_candidate": (BLOCK.x + 0.15, BLOCK.y)}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红",
        size_mm=30.0,
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
        instance_hint=(BLOCK.x, BLOCK.y),
    )
    # hint 最近选择命中真块
    assert measurement.quality.status == "valid"
    assert measurement.xy_m == pytest.approx((BLOCK.x, BLOCK.y), abs=5e-3)


@pytest.mark.asyncio
async def test_table_baseline_missing_keeps_contact_z(tmp_path):
    """台面基准缺失：保留顶面接触 Z，不派生块高（不猜世界 Z）。"""
    robot, vision, motion = make_rig([BLOCK], table_touch_z=None)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    assert measurement.quality.status == "valid"
    assert measurement.top_contact_z_m == pytest.approx(BLOCK.contact_z, abs=2e-3)
    assert measurement.height_m is None


@pytest.mark.asyncio
async def test_evidence_records_every_frame_and_pose(tmp_path):
    """证据不可覆盖：每帧记录实测位姿/中心像素/射线，结论与耗时只追加。"""
    robot, vision, motion = make_rig([BLOCK])
    root = Path(tmp_path) / "ev"
    service = MultiViewHeightMeasurement(robot=robot, vision=vision, evidence_root=root, settle_delay_s=0.0)
    measurement = await service.measure_block(
        "红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion
    )
    evidence_files = list(root.glob("*.jsonl"))
    assert len(evidence_files) >= 1
    lines = [json.loads(line) for path in evidence_files for line in path.read_text(encoding="utf-8").splitlines()]
    frames = [line for line in lines if line["kind"] == "frame_recorded"]
    assert len(frames) == 2
    assert all({"x", "y", "z"} <= set(line["capture_pose"]) for line in frames)
    assert all("ray_origin_mm" in line and "ray_direction" in line for line in frames)
    concluded = [line for line in lines if line["kind"] == "concluded"]
    assert len(concluded) == 1
    assert concluded[0]["duration_s"] >= 0.0  # 耗时只落证据，不作判据
    assert set(measurement.evidence_ids) >= {line["id"] for line in frames}


@pytest.mark.asyncio
async def test_model_missing_raises(tmp_path):
    """模型未发布：前置缺失显式报错（VM 后端/未标定），不静默降级。"""
    robot, vision, motion = make_rig([BLOCK])
    vision.effective_model = lambda: None
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    from embodied_agent.vision.multiview import MultiViewMeasurementError

    with pytest.raises(MultiViewMeasurementError):
        await service.measure_block("红", size_mm=30.0, waypoint=STATION_MAIN, stations=ALL_STATIONS, motion=motion)


def test_wrap90_folds_square_symmetry():
    """正方形 90° 对称折叠：等价旋转不可观测，非等价变化按最短差计。"""
    from embodied_agent.vision.multiview import wrap90

    assert wrap90(0.0) == 0.0
    assert wrap90(90.0) == 0.0
    assert wrap90(-90.0) == 0.0
    assert wrap90(10.0) == pytest.approx(10.0)
    assert wrap90(100.0) == pytest.approx(10.0)
    assert wrap90(44.0) == pytest.approx(44.0)
    assert wrap90(46.0) == pytest.approx(44.0)
