# SPDX-License-Identifier: Apache-2.0
"""吸盘垂直度标定（issue #268 / #254）：倾斜数学、存储、会话服务。"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（tests/vision 与 tests/agent 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
# agent 目录入 sys.path（testkit_data 符号；testkit_verticality 已随垂直度域迁入本目录）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from testkit_data import WAYPOINT_SOURCE_OBS  # noqa: E402
from testkit_verticality import (  # noqa: E402
    NOMINAL_RX,
    NOMINAL_RY,
    FakeMotion,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    nominal_pose,
)

from embodied_agent.calibration.verticality.math import (  # noqa: E402
    VerticalityStore,
    measure_tilt_correction,
)
from embodied_agent.calibration.verticality.session import (  # noqa: E402
    VERTICALITY_SEQUENCE,
    VerticalityCalibrationError,
    VerticalityCalibrationService,
)
from robot_protocol.compensation_math import RigidCorrection, apply_correction  # noqa: E402
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rotate_vector, rpy_to_quaternion  # noqa: E402


def _approach_axis(pose: RobotPose) -> tuple[float, float, float]:
    qw, qx, qy, qz = pose.quaternion
    return (
        2 * (qx * qz + qy * qw),
        2 * (qy * qz - qx * qw),
        1 - 2 * (qx * qx + qy * qy),
    )


class TestMeasureTiltCorrection:
    def test_recovers_operator_jogged_orientation(self):
        """ΔR = R_nom(rz)⁻¹·R_jog：合成 R_nom(rz)·ΔR 在参考 rz 下精确复现点动姿态。"""
        nominal = nominal_pose(rz_deg=-89.0)
        # 操作工点动 roll +2°、pitch -1°（世界系 RPY 加法，同 placement jog 口径）
        jogged_q = rpy_to_quaternion(nominal.rx + math.radians(2.0), nominal.ry - math.radians(1.0), nominal.rz)
        correction = measure_tilt_correction(
            reference_quaternion=rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, nominal.rz),
            jogged_quaternion=jogged_q,
        )
        corrected = apply_correction(nominal, correction)
        assert quaternion_angle_deg(corrected.quaternion, jogged_q) == pytest.approx(0.0, abs=1e-9)

    def test_correction_keeps_cup_axis_vertical_at_any_rz(self):
        """核心性质（issue #268）：杯轴（法兰系固结方向 d）在任意合成 rz 下恒垂直。

        注意不变量是杯轴 R(rz)·d，不是法兰 ẑ——法兰 ẑ 随 rz 画锥是 rz 进入
        R_nom 的正确物理（世界系预旋转）。完整 ΔR（不剥离扭转）下精确成立。
        """
        # 物理杯轴：法兰系内倾斜 2° 的固结方向
        tilt_q = rpy_to_quaternion(math.radians(2.0), math.radians(1.0), 0.0)
        cup_axis = rotate_vector(tilt_q, (0.0, 0.0, 1.0))
        rz_ref = math.radians(-89.0)
        nominal_q = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, rz_ref)
        # 操作工把杯轴点动到世界正下方：R_jog·d = -ẑ（取最小调整，世界系预旋转）
        current_axis = rotate_vector(nominal_q, cup_axis)
        align = _minimal_rotation_quat(current_axis, (0.0, 0.0, -1.0))
        jogged_q = _quat_mul(align, nominal_q)
        correction = measure_tilt_correction(reference_quaternion=nominal_q, jogged_quaternion=jogged_q)
        for rz_deg in (-130.0, -89.0, -20.0, 30.0, 44.0):
            synth_q = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, math.radians(rz_deg))
            synthesized = apply_correction(
                RobotPose(qw=synth_q[0], qx=synth_q[1], qy=synth_q[2], qz=synth_q[3]), correction
            )
            assert rotate_vector(synthesized.quaternion, cup_axis) == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)

    def test_yaw_jog_does_not_pollute_correction(self):
        """操作工的 yaw 点动被 rz 匹配的参考姿态吸收，ΔR ≈ 单位旋转。"""
        nominal = nominal_pose(rz_deg=-89.0)
        yaw_jogged_q = rpy_to_quaternion(nominal.rx, nominal.ry, nominal.rz + math.radians(30.0))
        pose = RobotPose(qw=yaw_jogged_q[0], qx=yaw_jogged_q[1], qy=yaw_jogged_q[2], qz=yaw_jogged_q[3])
        # 服务侧口径：参考姿态以确认时刻的实测 rz 构建
        reference_q = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, pose.rz)
        correction = measure_tilt_correction(reference_quaternion=reference_q, jogged_quaternion=pose.quaternion)
        assert correction.angle_deg == pytest.approx(0.0, abs=1e-6)


def _minimal_rotation_quat(source, target):
    """把单位向量 source 映到 target 的最小旋转四元数。"""
    import numpy as np

    s = np.asarray(source, dtype=float)
    t = np.asarray(target, dtype=float)
    axis = np.cross(s, t)
    norm = float(np.linalg.norm(axis))
    dot = float(np.clip(np.dot(s, t), -1.0, 1.0))
    if norm <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    half = math.atan2(norm, dot) / 2.0
    axis = axis / norm * math.sin(half)
    return (math.cos(half), float(axis[0]), float(axis[1]), float(axis[2]))


def _quat_mul(first, second):
    aw, ax, ay, az = first
    bw, bx, by, bz = second
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


class TestVerticalityStore:
    def test_load_without_file_is_none(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        assert store.load() is None
        assert store.fingerprint() is None

    def test_save_load_round_trip_and_fingerprint(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        half = math.radians(2.0) / 2.0
        correction = RigidCorrection(quaternion=(math.cos(half), math.sin(half), 0.0, 0.0))
        store.save(correction, reference={"waypoint": WAYPOINT_SOURCE_OBS, "rx_deg": 177.0, "ry_deg": 1.0})
        restored = store.load()
        assert restored is not None
        assert quaternion_angle_deg(restored.quaternion, correction.quaternion) == pytest.approx(0.0, abs=1e-9)
        first = store.fingerprint()
        assert first
        store.save(RigidCorrection(), reference={"waypoint": WAYPOINT_SOURCE_OBS, "rx_deg": 177.0, "ry_deg": 1.0})
        assert store.fingerprint() != first  # 内容变化 → 指纹变化（失效链触发依据）

    def test_delete(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        store.save(RigidCorrection(), reference={"waypoint": WAYPOINT_SOURCE_OBS, "rx_deg": 177.0, "ry_deg": 1.0})
        store.delete()
        assert store.load() is None
        assert store.fingerprint() is None


@pytest.fixture
def config(monkeypatch):
    monkeypatch.delenv("VISION_BACKEND", raising=False)
    from embodied_agent.config import AppConfig

    return AppConfig(_env_file=None)


@pytest.fixture
def harness(tmp_path, config):
    robot = FakeRobot(nominal_pose())
    motion = FakeMotion(robot)
    store = VerticalityStore(calibration_root=tmp_path / "calib")
    changes: list[str] = []
    service = VerticalityCalibrationService(
        robot=robot,
        waypoints=FakeWaypoints(),
        store=store,
        config=config,
        motion=FakeMotionManager(motion),
        is_task_busy=lambda: False,
        on_change=lambda: changes.append("changed"),
    )
    return SimpleNamespace(service=service, robot=robot, motion=motion, store=store, changes=changes)


class TestInvalidationChain:
    """失效链（issue #268）：垂直度标定/重测 → 指纹变化 → 下游样本与经验自动作废。"""

    def test_fingerprints_include_verticality_only_when_calibrated(self, tmp_path):
        from camera_model_testkit import publish_synthetic_model

        from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints
        from embodied_agent.camera.store import CameraModelStore

        store = VerticalityStore(calibration_root=tmp_path)
        camera_store = CameraModelStore(tmp_path / "camera_model.json")
        publish_synthetic_model(camera_store)

        without = resolve_calibration_fingerprints(camera_store, verticality_fingerprint=store.fingerprint())
        assert "verticality" not in without  # 未标定：键缺省，旧样本不受影响
        store.save(RigidCorrection(), reference={"waypoint": WAYPOINT_SOURCE_OBS})
        with_v = resolve_calibration_fingerprints(camera_store, verticality_fingerprint=store.fingerprint())
        assert with_v["verticality"] == store.fingerprint()
        assert set(without.keys()).issubset(set(with_v.keys()))


class TestVerticalitySession:
    @pytest.mark.asyncio
    async def test_start_requires_scene_confirmation(self, harness):
        with pytest.raises(VerticalityCalibrationError, match="确认"):
            await harness.service.start(scene_confirmed=False)

    @pytest.mark.asyncio
    async def test_jog_confirm_saves_correction_and_fires_invalidation(self, harness):
        await harness.service.start(scene_confirmed=True)
        assert harness.service.status_view()["stage"] == "jogging"
        # 操作工点动 roll +2° ×4（fake 机械臂按真机口径回报新位姿）
        for _ in range(4):
            await harness.service.jog(axis="roll", direction=1, rotation_step_deg=2.0)
        view = await harness.service.confirm_step("jogging")
        assert view["stage"] == "complete"
        correction = harness.store.load()
        assert correction is not None
        # ΔR 应把名义姿态的杯轴修正到点动姿态的杯轴
        corrected = apply_correction(nominal_pose(), correction)
        assert _approach_axis(corrected) == pytest.approx(_approach_axis(harness.robot.pose), abs=1e-6)
        assert harness.changes == ["changed"]  # 失效链：ΔT_mean 与补偿经验作废

    @pytest.mark.asyncio
    async def test_jog_rotation_boundary_enforced(self, harness):
        await harness.service.start(scene_confirmed=True)
        with pytest.raises(VerticalityCalibrationError, match="边界"):
            for _ in range(20):  # 5°×20=100°，必触 45° 硬边界
                await harness.service.jog(axis="roll", direction=1, rotation_step_deg=5.0)
        # 边界内已执行的点动不超过 45°
        assert len(harness.motion.rotations) <= 9

    @pytest.mark.asyncio
    async def test_cancel_leaves_store_untouched(self, harness):
        await harness.service.start(scene_confirmed=True)
        await harness.service.cancel()
        assert harness.service.status_view()["stage"] == "idle"
        assert harness.store.load() is None

    @pytest.mark.asyncio
    async def test_marker_recovery_after_restart(self, harness, config):
        await harness.service.start(scene_confirmed=True)
        restarted = VerticalityCalibrationService(
            robot=FakeRobot(nominal_pose()),
            waypoints=FakeWaypoints(),
            store=harness.store,
            config=config,
            motion=FakeMotionManager(FakeMotion(FakeRobot(nominal_pose()))),
            is_task_busy=lambda: False,
        )
        assert restarted.status_view()["stage"] == "recovery_required"
        await restarted.resolve_recovery()
        assert restarted.status_view()["stage"] == "idle"


class TestDeleteStoredData:
    """删除已落盘垂直度校正/工具尖点（issue #647）：二次确认、阶段守卫、缓存清空、失效链与幂等。"""

    @pytest.mark.asyncio
    async def test_delete_stored_correction(self, harness):
        """ΔR 落盘后删除：store/缓存清空、status_view 自动反映未标定、触发失效链。"""
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm_step("jogging")
        assert harness.store.load() is not None
        view = await harness.service.delete_stored_correction(confirmed=True)
        assert harness.store.load() is None
        assert harness.service.current_correction() is None
        assert view["calibrated"] is False
        assert view["correction_angle_deg"] is None
        assert harness.changes == ["changed", "changed"]  # confirm 一次 + 删除一次

    @pytest.mark.asyncio
    async def test_delete_stored_correction_requires_confirmation(self, harness):
        """不带 confirmed 时拒绝删除（409 confirmation_required），落盘不受影响。"""
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm_step("jogging")
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.delete_stored_correction(confirmed=False)
        assert excinfo.value.status_code == 409
        assert excinfo.value.reason == "confirmation_required"
        assert harness.store.load() is not None
        assert harness.changes == ["changed"]  # 拒绝删除不触发失效链

    @pytest.mark.asyncio
    async def test_delete_stored_correction_rejected_during_session(self, harness):
        await harness.service.start(scene_confirmed=True)  # jogging 阶段
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.delete_stored_correction(confirmed=True)
        assert excinfo.value.status_code == 409
        assert excinfo.value.reason == "session_active"

    @pytest.mark.asyncio
    async def test_delete_stored_correction_idempotent(self, harness):
        """未标定时删除幂等（store.delete 自带 missing_ok），不报错。"""
        view = await harness.service.delete_stored_correction(confirmed=True)
        assert view["calibrated"] is False
        await harness.service.delete_stored_correction(confirmed=True)
        assert harness.store.load() is None


class TestVerticalitySequence:
    """序列引擎形态（issue #672 期 3 PR-C）：单步序列聚合、stage 游标派生、恢复态无序列。"""

    @pytest.mark.asyncio
    async def test_start_builds_sequence_with_legacy_stage_value(self, harness):
        """start 建序列（VERTICALITY_SEQUENCE 实例化）：stage 由游标派生 = jogging
        （与旧 stage 词表一致），sequence 聚合含步骤中文显示名（前端步骤条数据源）。"""
        await harness.service.start(scene_confirmed=True)
        view = harness.service.status_view()
        assert view["stage"] == "jogging"
        assert view["current"] == "jogging"
        assert [(s["id"], s["label"]) for s in view["sequence"]] == [("jogging", "点动校准")]
        assert view["sequence"][0]["state"] == "active"

    @pytest.mark.asyncio
    async def test_confirm_completes_sequence_and_marker_cleared(self, harness):
        """confirm 后序列全 done、stage=complete（终态保留会话与 runner 供结果展示）；marker 已清。"""
        await harness.service.start(scene_confirmed=True)
        view = await harness.service.confirm_step("jogging")
        assert view["stage"] == "complete"
        assert view["current"] is None
        assert [s["state"] for s in view["sequence"]] == ["done"]
        assert harness.store.load_session_marker() is None
        # end 收口回 idle（序列与会话一并清）
        end_view = await harness.service.end()
        assert end_view["stage"] == "idle"
        assert end_view["sequence"] == []

    @pytest.mark.asyncio
    async def test_recovery_stage_has_no_sequence(self, harness, config):
        """恢复态是服务级阶段、包裹在序列之外：聚合为空、步骤端点拒绝（不进序列）。"""
        await harness.service.start(scene_confirmed=True)
        restarted = VerticalityCalibrationService(
            robot=FakeRobot(nominal_pose()),
            waypoints=FakeWaypoints(),
            store=harness.store,
            config=config,
            motion=FakeMotionManager(FakeMotion(FakeRobot(nominal_pose()))),
            is_task_busy=lambda: False,
        )
        view = restarted.status_view()
        assert view["stage"] == "recovery_required"
        assert view["sequence"] == [] and view["current"] is None
        with pytest.raises(VerticalityCalibrationError, match="不在点动阶段"):
            await restarted.confirm_step("jogging")

    @pytest.mark.asyncio
    async def test_required_step_skip_rejected(self, harness):
        """单步为必需步（无缺省回退路径）：skip 400 拒绝且序列不动（无可选步，
        按 plane 口径豁免「删除步骤零改动」抽检——删唯一必需步流程不成立）。"""
        from embodied_agent.calibration.sequence import CalibrationStep

        await harness.service.start(scene_confirmed=True)
        assert [step.skippable for step in VERTICALITY_SEQUENCE] == [False]
        assert issubclass(VERTICALITY_SEQUENCE[0], CalibrationStep)
        with pytest.raises(VerticalityCalibrationError, match="不可跳过") as excinfo:
            await harness.service.skip_step("jogging")
        assert excinfo.value.status_code == 400
        assert harness.service.status_view()["current"] == "jogging"  # 游标不动
