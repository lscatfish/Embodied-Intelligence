# SPDX-License-Identifier: Apache-2.0
"""多目高度测量状态机 L1 测试（issue #1332 §10 L1 + #1360 canonical 入口）。

默认双目成功直接返回；基线不足追加第三帧；漏检/移动/身份不确定 → 结构化
inconsistent（调用方触发重观测，多目内部不换身份继续）；异常帧剔除；失败
计数达上限显式 unresolved；相机采集层失败保留轨迹；证据不可覆盖追加。

#1360 验收：调用方提供 canonical instance（``make_instance``），断言结果
instance_id 恒等于请求实例、多目模块内无任何身份生成、内部不换 ID。
世界真值经 testkit oracle 渲染，断言只走公开接口。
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
    make_instance,
    make_rig,
)

from embodied_agent.vision.multiview import MultiViewHeightMeasurement  # noqa: E402

# 合成块：顶面接触高度 33mm（低于锚定面），顶面 30mm 规格
BLOCK = SyntheticBlock(x=0.55, y=-0.24, contact_z=ANCHOR_TOUCH - 0.033, size_mm=30.0)
ALL_STATIONS = [STATION_MAIN, STATION_FAR, STATION_SIDE]
INSTANCE_ID = "obs-inst-0001"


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


def read_evidence(tmp_path) -> list[dict]:
    """读取全部证据行（多文件追加式 JSONL）。"""
    files = list((Path(tmp_path) / "ev").glob("*.jsonl"))
    return [json.loads(line) for path in files for line in path.read_text(encoding="utf-8").splitlines()]


def test_module_has_no_identity_generation():
    """#1360 验收：多目模块内无任何身份生成入口，不导出 new_instance_id。"""
    import embodied_agent.vision.multiview as module

    assert not hasattr(module, "new_instance_id")
    assert not hasattr(module.MultiViewHeightMeasurement, "measure_block")


@pytest.mark.asyncio
async def test_default_binocular_returns_valid_with_requested_instance(tmp_path):
    """双帧最小输入：粗拍 + 归中精拍（归中移位即基线）全绿直接返回；
    结果 instance_id 恒等于调用方请求的 canonical 实例（内部不换 ID）。"""
    robot, vision, motion = make_rig([BLOCK])
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "valid"
    assert measurement.quality.frame_count == 2
    assert measurement.instance_id == INSTANCE_ID
    assert measurement.top_contact_z_m == pytest.approx(BLOCK.contact_z, abs=2e-3)  # 2mm
    assert measurement.xy_m == pytest.approx((BLOCK.x, BLOCK.y), abs=3e-3)
    assert measurement.height_m == pytest.approx(BLOCK.contact_z - TABLE_TOUCH, abs=3e-3)
    assert measurement.top_world_z_m is None  # 无独立转换链不猜世界 Z
    assert measurement.bound_frame_id is not None
    assert measurement.angle_deg == pytest.approx(0.0, abs=2.0)
    # 动作绑定帧的位姿来自实测法兰位姿（归中位）
    assert measurement.capture_pose is not None
    assert len(motion.centered_moves) == 1
    # 证据只含一个 instance_started（请求身份），无第二实例
    lines = read_evidence(tmp_path)
    starts = [line for line in lines if line["kind"] == "instance_started"]
    assert len(starts) == 1
    assert starts[0]["instance_id"] == INSTANCE_ID


@pytest.mark.asyncio
async def test_baseline_insufficient_appends_station(tmp_path):
    """基线不足追加第三帧：块在光心正下方（归中移位≈0）→ 双目不足 → 换远站。"""
    centered_block = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.028, size_mm=28.0)
    robot, vision, motion = make_rig([centered_block])
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(centered_block, color="CYAN"),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "valid"
    # 近共线帧收缩（基线不足时窗口只留最新一帧）：保留帧 + 远站 = 2 帧双目
    assert measurement.quality.frame_count == 2
    # 质量类异常（基线不足）在候选序列耗尽才计数（方案 §5.2）：序列内换站
    # 恢复成功 = 0 次异常（即时异常类见其它用例）
    assert measurement.quality.failure_count == 0
    assert measurement.instance_id == make_instance(centered_block, color="CYAN").instance_id
    assert measurement.top_contact_z_m == pytest.approx(centered_block.contact_z, abs=2e-3)
    assert measurement.size_mm == 28.0
    assert STATION_FAR in motion.gotos


@pytest.mark.asyncio
async def test_baseline_insufficient_eventually_fails_unresolved(tmp_path):
    """基线不足持续（基线闸收紧到远超可达值，所有站组合都不足）→ 序列反复
    耗尽累计质量类失败 → 达上限返回 unresolved（无高度、无兜底）。

    块贴近锚平面（接触 Z ≈ 锚定 Z）使跨站关联的参考重投影无视差误差，稳定
    走到「恒基线不足」路径而不误触身份不确定。
    """
    near_anchor = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.001, size_mm=30.0)
    robot, vision, motion = make_rig([near_anchor])
    service = MultiViewHeightMeasurement(
        robot=robot,
        vision=vision,
        evidence_root=Path(tmp_path) / "ev",
        settle_delay_s=0.0,
        min_lateral_baseline_mm=500.0,  # 远超合成场景任何站对可达基线 → 恒基线不足
    )
    measurement = await service.measure_instance(
        instance=make_instance(near_anchor, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "unresolved"
    assert measurement.quality.failure_count == 3
    assert measurement.instance_id == INSTANCE_ID
    assert measurement.top_contact_z_m is None
    assert measurement.height_m is None
    with pytest.raises(ValueError):
        measurement.require_executable(action="抓取")


@pytest.mark.asyncio
async def test_miss_with_track_returns_inconsistent_keeps_instance(tmp_path):
    """窗口有轨迹时漏检（归中精拍丢目标）= 连续性无法证明：返回 inconsistent，
    不重置换身份继续；instance_id 恒等于请求实例（内部不换 ID）。"""
    script = CaptureScript(steps=[{}, {"miss": True}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "inconsistent"
    assert measurement.instance_id == INSTANCE_ID
    assert measurement.top_contact_z_m is None
    lines = read_evidence(tmp_path)
    resets = [line for line in lines if line["kind"] == "window_reset"]
    assert any(line["reason"] == "center_unreliable" for line in resets)
    # 只建立一个请求实例的证据，无第二个 instance_started
    starts = [line for line in lines if line["kind"] == "instance_started"]
    assert len(starts) == 1
    assert starts[0]["instance_id"] == INSTANCE_ID


@pytest.mark.asyncio
async def test_movement_returns_inconsistent_keeps_instance(tmp_path):
    """物块被移动（世界系 XY 变化超静止阈值）→ 返回 inconsistent 而不是重置
    换身份继续测量；instance_id 恒等于请求实例（#1360 核心验收：不换 ID）。"""
    centered_block = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.033, size_mm=30.0)
    # 20mm：在关联邻域（60px≈22mm）内通过关联、超静止阈值（15mm）触发静止检查
    moved_xy = (centered_block.x + 0.02, centered_block.y)
    script = CaptureScript(steps=[{}, {}, {"move_to": moved_xy}])
    robot, vision, motion = make_rig([centered_block], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(centered_block, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "inconsistent"
    assert measurement.instance_id == INSTANCE_ID
    assert measurement.top_contact_z_m is None
    lines = read_evidence(tmp_path)
    # 20mm 移动把块推出关联邻域（基线不足窗口收缩后 track 为 None，关联按首帧
    # 参考锚重投影）→ 关联失败归因 identity_uncertain（旧 #1332 测试同口径）
    assert any(line["kind"] == "window_reset" and line["reason"] == "identity_uncertain" for line in lines)
    starts = [line for line in lines if line["kind"] == "instance_started"]
    assert len(starts) == 1
    assert starts[0]["instance_id"] == INSTANCE_ID


@pytest.mark.asyncio
async def test_identity_uncertain_with_track_returns_inconsistent(tmp_path):
    """窗口有轨迹时关联不唯一（换站帧邻域内多候选）→ 身份不确定返回 inconsistent，
    不重置换身份继续；instance_id 恒等于请求实例。"""
    centered_block = SyntheticBlock(x=0.466, y=-0.244, contact_z=ANCHOR_TOUCH - 0.028, size_mm=30.0)
    # 邻域内 ghost（10mm < 关联半径）：换站帧两候选都在轨迹邻域 → 关联不唯一
    ghost_xy = (centered_block.x + 0.01, centered_block.y)
    script = CaptureScript(steps=[{}, {}, {"extra_candidate": ghost_xy}])
    robot, vision, motion = make_rig([centered_block], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(centered_block, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "inconsistent"
    assert measurement.instance_id == INSTANCE_ID
    lines = read_evidence(tmp_path)
    assert any(line["kind"] == "window_reset" and line["reason"] == "identity_uncertain" for line in lines)


@pytest.mark.asyncio
async def test_residual_outlier_discarded(tmp_path):
    """残差异常帧剔除：剔除计数入证据，剩余窗口按规格合法收敛。

    双帧窗口（首站粗拍+归中精拍）下两点平差的帧间残差模恒等分——合成单帧
    注入的三角化误差被对称均摊，"剔除残差最大帧"在浮点尾数上不可判定（平台
    间可翻转，CI Windows runner 实测）。两条收敛路径均为规格合法行为并全量
    锁定不变量：
    - 剔除噪声帧（本地路径）→ 剩余帧重算 valid；
    - 剔除基准帧（CI 路径）→ 保留污染参考帧，后续站身份不确定 → inconsistent
      （#1340 H3 规格：身份不确定返回结构化结果由调用方重观测）。
    """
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
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    # 两种收敛路径的共同不变量：剔除确实发生且入证据、实例身份不被偷换
    assert measurement.quality.discarded_frame_count == 1
    assert measurement.instance_id == INSTANCE_ID
    lines = read_evidence(tmp_path)
    assert any(line["kind"] == "frame_discarded" for line in lines)
    assert any(line["kind"] == "triangulated" for line in lines)
    if measurement.quality.status == "valid":
        # 路径 A：剔噪声帧 → 剩余帧重算通过
        assert measurement.quality.reprojection_rms_px <= 1.5
    else:
        # 路径 B：剔基准帧 → 污染参考帧触发身份不确定，规格允许的保守失败
        assert measurement.quality.status == "inconsistent"
        failures = [line for line in lines if line["kind"] == "failure"]
        assert any(line["reason"] == "identity_uncertain" for line in failures)


@pytest.mark.asyncio
async def test_failure_cap_returns_unresolved(tmp_path):
    """异常累计达到上限（默认 3）显式失败：无高度、无兜底；漏检不清成功帧计数。"""
    script = CaptureScript(steps=[{"miss": True}] * 10)
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    assert measurement.quality.status == "unresolved"
    assert measurement.quality.failure_count == 3
    assert measurement.instance_id == INSTANCE_ID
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
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    # 采集失败发生在归中精拍：粗拍帧保留（窗口不清空），换站补帧后可评
    assert measurement.quality.status == "valid"
    lines = read_evidence(tmp_path)
    assert any(line["kind"] == "failure" and line["reason"] == "capture_failed" for line in lines)
    assert not any(line["kind"] == "window_reset" for line in lines)


@pytest.mark.asyncio
async def test_multi_candidate_with_requested_center_selects_nearest(tmp_path):
    """首帧多候选：请求实例位置提示（center_xy_m）选最近成功；结果身份不变。"""
    script = CaptureScript(steps=[{"extra_candidate": (BLOCK.x + 0.15, BLOCK.y)}])
    robot, vision, motion = make_rig([BLOCK], script=script)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
    )
    # 请求位置最近选择命中真块
    assert measurement.quality.status == "valid"
    assert measurement.xy_m == pytest.approx((BLOCK.x, BLOCK.y), abs=5e-3)
    assert measurement.instance_id == INSTANCE_ID


@pytest.mark.asyncio
async def test_table_baseline_missing_keeps_contact_z(tmp_path):
    """台面基准缺失：保留顶面接触 Z，不派生块高（不猜世界 Z）。"""
    robot, vision, motion = make_rig([BLOCK], table_touch_z=None)
    service = MultiViewHeightMeasurement(
        robot=robot, vision=vision, evidence_root=Path(tmp_path) / "ev", settle_delay_s=0.0
    )
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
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
    measurement = await service.measure_instance(
        instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
        waypoint=STATION_MAIN,
        stations=ALL_STATIONS,
        motion=motion,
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
        await service.measure_instance(
            instance=make_instance(BLOCK, instance_id=INSTANCE_ID),
            waypoint=STATION_MAIN,
            stations=ALL_STATIONS,
            motion=motion,
        )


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
