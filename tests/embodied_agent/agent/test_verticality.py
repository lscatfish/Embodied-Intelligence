"""吸盘垂直度标定（issue #268 / #254）：倾斜数学、存储、会话服务。"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # agent 目录入 sys.path（testkit_data 符号）

from testkit_data import WAYPOINT_SOURCE_OBS  # noqa: E402

from embodied_agent.calibration.placement import (  # noqa: E402
    RigidCorrection,
    apply_correction,
)
from embodied_agent.calibration.verticality import (  # noqa: E402
    VerticalityStore,
    measure_tilt_correction,
)
from embodied_agent.calibration.verticality_session import (  # noqa: E402
    VerticalityCalibrationError,
    VerticalityCalibrationService,
    VerticalityStage,
)
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rotate_vector, rpy_to_quaternion  # noqa: E402

# 真机下视姿态约定：翻转由 rx 承载（rx≈π，ry≈0）
NOMINAL_RX = math.pi - 0.03
NOMINAL_RY = 0.02


def _nominal_pose(rz_deg: float = -89.0, x=0.4, y=-0.2, z=0.15) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, math.radians(rz_deg))
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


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
        nominal = _nominal_pose(rz_deg=-89.0)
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
        nominal = _nominal_pose(rz_deg=-89.0)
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


class TestToolTipStore:
    """工具尖点 t̄ 持久化（issue #291）：与 ΔR 独立生命周期，并入失效链指纹。"""

    def test_load_without_file_is_none(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        assert store.load_tool_tip() is None
        assert store.tool_tip_status() is None

    def test_save_load_round_trip(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        store.save_tool_tip((0.008, -0.005, -0.15), presses=4, residual_rms_mm=0.31)
        assert store.load_tool_tip() == pytest.approx((0.008, -0.005, -0.15), abs=1e-12)
        status = store.tool_tip_status()
        assert status["tool_tip_mm"] == pytest.approx([8.0, -5.0, -150.0])
        assert status["presses"] == 4
        assert status["residual_rms_mm"] == pytest.approx(0.31)

    def test_tool_tip_changes_fingerprint(self, tmp_path):
        """t̄ 参与 anchor 地图基准补偿：重测后旧样本/经验必须按指纹失效。"""
        store = VerticalityStore(calibration_root=tmp_path)
        store.save(RigidCorrection(), reference={"waypoint": WAYPOINT_SOURCE_OBS})
        without_tip = store.fingerprint()
        store.save_tool_tip((0.008, -0.005, -0.15), presses=3, residual_rms_mm=0.2)
        assert store.fingerprint() != without_tip

    def test_invalid_schema_rejected(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        store.root.mkdir(parents=True)
        store.tool_tip_path.write_text('{"schema_version": 99, "tool_tip": [0, 0, -0.1]}', encoding="utf-8")
        with pytest.raises(ValueError, match="工具尖点"):
            store.load_tool_tip()


class FakeRobot:
    def __init__(self, pose: RobotPose):
        self.pose = pose

    async def get_pose(self):
        return self.pose

    async def probe(self):
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "name": name, "ok": True, "reason": None} for name in names]


class FakeWaypoints:
    def __init__(self):
        self._pose = _nominal_pose()

    def get(self, name):
        return self._pose if name == WAYPOINT_SOURCE_OBS else None


class FakeMotion:
    """旋转点动直接作用于 fake 机械臂位姿（世界系 RPY 加法，同真机 rotate_rel 口径）。"""

    def __init__(self, robot):
        self.robot = robot
        self.rotations: list[tuple] = []
        self.translations: list[tuple] = []

    async def jog_rotation(self, droll, dpitch, dyaw):
        self.rotations.append((droll, dpitch, dyaw))
        pose = self.robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self.robot.pose = RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return True

    async def jog_translation(self, dx, dy, dz):
        self.translations.append((dx, dy, dz))
        pose = self.robot.pose
        self.robot.pose = RobotPose(
            x=pose.x + dx, y=pose.y + dy, z=pose.z + dz, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz
        )
        return True

    async def return_home(self):
        return True


class FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("VISION_BACKEND", "opencv")
    from embodied_agent.config import AppConfig

    return AppConfig(_env_file=None)


@pytest.fixture
def harness(tmp_path, config):
    robot = FakeRobot(_nominal_pose())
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

        from embodied_agent.calibration.camera_model_store import CameraModelStore
        from embodied_agent.calibration.placement import resolve_calibration_fingerprints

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
        assert harness.service.status_view()["stage"] == VerticalityStage.JOGGING.value
        # 操作工点动 roll +2° ×4（fake 机械臂按真机口径回报新位姿）
        for _ in range(4):
            await harness.service.jog(axis="roll", direction=1, rotation_step_deg=2.0)
        view = await harness.service.confirm()
        assert view["stage"] == VerticalityStage.COMPLETE.value
        correction = harness.store.load()
        assert correction is not None
        # ΔR 应把名义姿态的杯轴修正到点动姿态的杯轴
        corrected = apply_correction(_nominal_pose(), correction)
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
        assert harness.service.status_view()["stage"] == VerticalityStage.IDLE.value
        assert harness.store.load() is None

    @pytest.mark.asyncio
    async def test_marker_recovery_after_restart(self, harness, config):
        await harness.service.start(scene_confirmed=True)
        restarted = VerticalityCalibrationService(
            robot=FakeRobot(_nominal_pose()),
            waypoints=FakeWaypoints(),
            store=harness.store,
            config=config,
            motion=FakeMotionManager(FakeMotion(FakeRobot(_nominal_pose()))),
            is_task_busy=lambda: False,
        )
        assert restarted.status_view()["stage"] == VerticalityStage.RECOVERY_REQUIRED.value
        await restarted.resolve_recovery()
        assert restarted.status_view()["stage"] == VerticalityStage.IDLE.value


# 尖点标定真值几何（issue #291）：杯尖向量与尖点世界坐标
TIP_TRUE = (0.008, -0.005, -0.15)
POINT_TRUE = (0.45, -0.18, 0.02)


def _tip_press_pose(rx_deg: float, ry_deg: float, rz_deg: float) -> RobotPose:
    """物理一致的压点位姿：F = p − R·t̄（杯尖恰在尖点上）。"""
    quaternion = rpy_to_quaternion(math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg))
    offset = rotate_vector(quaternion, TIP_TRUE)
    return RobotPose(
        x=POINT_TRUE[0] - offset[0],
        y=POINT_TRUE[1] - offset[1],
        z=POINT_TRUE[2] - offset[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


class TestTipCalibration:
    """尖点标定阶段（issue #291）：零自动运动，用户逐次点动压点解 t̄。"""

    async def _reach_tip_stage(self, harness):
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm()
        view = await harness.service.start_tip_calibration(scene_confirmed=True)
        assert view["stage"] == VerticalityStage.TIP_CALIBRATION.value

    @pytest.mark.asyncio
    async def test_tip_start_requires_complete_and_scene_confirmation(self, harness):
        await harness.service.start(scene_confirmed=True)
        with pytest.raises(VerticalityCalibrationError, match="调平确认"):
            await harness.service.start_tip_calibration(scene_confirmed=True)
        await harness.service.confirm()
        with pytest.raises(VerticalityCalibrationError, match="释放物块"):
            await harness.service.start_tip_calibration(scene_confirmed=False)

    @pytest.mark.asyncio
    async def test_tip_flow_solves_saves_and_fires_invalidation(self, harness):
        """主流程：4 个多样姿态压点 → 解出 t̄ → 落盘 + 缓存刷新 + 失效链触发。"""
        await self._reach_tip_stage(harness)
        for rx, ry, rz in ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0)):
            harness.robot.pose = _tip_press_pose(rx, ry, rz)
            view = await harness.service.tip_press()
        assert view["tip_press_count"] == 4
        view = await harness.service.tip_confirm()
        assert view["stage"] == VerticalityStage.COMPLETE.value
        assert harness.store.load_tool_tip() == pytest.approx(TIP_TRUE, abs=1e-9)
        assert harness.service.current_tool_tip() == pytest.approx(TIP_TRUE, abs=1e-9)
        assert harness.changes == ["changed", "changed"]  # ΔR 一次、t̄ 一次
        assert view["tool_tip"]["presses"] == 4

    @pytest.mark.asyncio
    async def test_tip_confirm_rejects_degenerate_presses(self, harness):
        """近似同姿态压点集：拒解、不落盘、停在尖点阶段可继续补压。"""
        await self._reach_tip_stage(harness)
        for _ in range(3):
            harness.robot.pose = _tip_press_pose(180.0, 0.0, -90.0)
            await harness.service.tip_press()
        with pytest.raises(VerticalityCalibrationError, match="姿态差异不足"):
            await harness.service.tip_confirm()
        assert harness.store.load_tool_tip() is None
        assert harness.service.status_view()["stage"] == VerticalityStage.TIP_CALIBRATION.value

    @pytest.mark.asyncio
    async def test_tip_press_requires_tip_stage(self, harness):
        await harness.service.start(scene_confirmed=True)
        with pytest.raises(VerticalityCalibrationError, match="尖点标定阶段"):
            await harness.service.tip_press()

    @pytest.mark.asyncio
    async def test_tip_jog_translation_controls_z(self, harness):
        """z 高度用户逐档控制（防撞要求）：z 点动精确改变当前位姿真值。"""
        await self._reach_tip_stage(harness)
        start_z = harness.robot.pose.z
        view = await harness.service.tip_jog(axis="z", direction=-1, translation_step_mm=2.0)
        assert harness.robot.pose.z == pytest.approx(start_z - 0.002, abs=1e-9)
        assert view["current_pose_xyz_mm"][2] == pytest.approx((start_z - 0.002) * 1000.0, abs=1e-6)
        with pytest.raises(VerticalityCalibrationError, match="平移步长"):
            await harness.service.tip_jog(axis="z", direction=-1, translation_step_mm=3.0)

    @pytest.mark.asyncio
    async def test_tip_jog_rotation_boundary_enforced(self, harness):
        await self._reach_tip_stage(harness)
        with pytest.raises(VerticalityCalibrationError, match="边界"):
            for _ in range(20):
                await harness.service.tip_jog(axis="roll", direction=1, rotation_step_deg=5.0)
        assert len(harness.motion.rotations) <= 9

    @pytest.mark.asyncio
    async def test_tip_cancel_clears_stage_without_saving(self, harness):
        await self._reach_tip_stage(harness)
        harness.robot.pose = _tip_press_pose(180.0, 0.0, -90.0)
        await harness.service.tip_press()
        view = await harness.service.cancel()
        assert view["stage"] == VerticalityStage.IDLE.value
        assert harness.store.load_tool_tip() is None


async def _reach_tip_stage_module(harness):
    """驱动会话到尖点标定阶段（模块级，供撤销/删除测试复用）。"""
    await harness.service.start(scene_confirmed=True)
    await harness.service.confirm()
    view = await harness.service.start_tip_calibration(scene_confirmed=True)
    assert view["stage"] == VerticalityStage.TIP_CALIBRATION.value


class TestTipPressUndo:
    """撤销上一次压点（issue #647）。"""

    async def _press(self, harness, presses):
        for rx, ry, rz in presses:
            harness.robot.pose = _tip_press_pose(rx, ry, rz)
            await harness.service.tip_press()

    @pytest.mark.asyncio
    async def test_undo_pops_last_press(self, harness):
        """弹出末尾压点：原样补回后解算结果与未撤销一致。"""
        await _reach_tip_stage_module(harness)
        presses = ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0))
        await self._press(harness, presses)
        view = await harness.service.tip_press_undo()
        assert view["tip_press_count"] == 3
        # 弹掉的是末尾压点：补回同姿态压点后解算 t̄ 与未撤销一致
        harness.robot.pose = _tip_press_pose(*presses[-1])
        await harness.service.tip_press()
        view = await harness.service.tip_confirm()
        assert view["stage"] == VerticalityStage.COMPLETE.value
        assert harness.store.load_tool_tip() == pytest.approx(TIP_TRUE, abs=1e-9)

    @pytest.mark.asyncio
    async def test_undo_empty_list_is_400(self, harness):
        await _reach_tip_stage_module(harness)
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.tip_press_undo()
        assert excinfo.value.status_code == 400
        assert "可撤销" in excinfo.value.detail

    @pytest.mark.asyncio
    async def test_undo_outside_tip_stage_is_409(self, harness):
        await harness.service.start(scene_confirmed=True)  # jogging 阶段
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.tip_press_undo()
        assert excinfo.value.status_code == 409


class TestDeleteStoredData:
    """删除已落盘垂直度校正/工具尖点（issue #647）：阶段守卫、缓存清空、失效链与幂等。"""

    @pytest.mark.asyncio
    async def test_delete_stored_correction(self, harness):
        """ΔR 落盘后删除：store/缓存清空、status_view 自动反映未标定、触发失效链。"""
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm()
        assert harness.store.load() is not None
        view = await harness.service.delete_stored_correction()
        assert harness.store.load() is None
        assert harness.service.current_correction() is None
        assert view["calibrated"] is False
        assert view["correction_angle_deg"] is None
        assert harness.changes == ["changed", "changed"]  # confirm 一次 + 删除一次

    @pytest.mark.asyncio
    async def test_delete_stored_correction_rejected_during_session(self, harness):
        await harness.service.start(scene_confirmed=True)  # jogging 阶段
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.delete_stored_correction()
        assert excinfo.value.status_code == 409
        assert "会话进行中" in excinfo.value.detail

    @pytest.mark.asyncio
    async def test_delete_stored_correction_idempotent(self, harness):
        """未标定时删除幂等（store.delete 自带 missing_ok），不报错。"""
        view = await harness.service.delete_stored_correction()
        assert view["calibrated"] is False
        await harness.service.delete_stored_correction()
        assert harness.store.load() is None

    @pytest.mark.asyncio
    async def test_delete_stored_tool_tip(self, harness):
        """t̄ 落盘后删除：store/缓存清空、status_view 的 tool_tip 自动为 None、触发失效链。"""
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm()
        await harness.service.start_tip_calibration(scene_confirmed=True)
        for rx, ry, rz in ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0)):
            harness.robot.pose = _tip_press_pose(rx, ry, rz)
            await harness.service.tip_press()
        await harness.service.tip_confirm()
        assert harness.store.load_tool_tip() is not None
        view = await harness.service.delete_stored_tool_tip()
        assert harness.store.load_tool_tip() is None
        assert harness.service.current_tool_tip() is None
        assert view["tool_tip"] is None
        assert harness.changes == ["changed"] * 3  # ΔR、t̄、删除各一次

    @pytest.mark.asyncio
    async def test_delete_stored_tool_tip_rejected_during_session(self, harness):
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm()
        await harness.service.start_tip_calibration(scene_confirmed=True)  # 尖点标定阶段
        with pytest.raises(VerticalityCalibrationError) as excinfo:
            await harness.service.delete_stored_tool_tip()
        assert excinfo.value.status_code == 409

    @pytest.mark.asyncio
    async def test_delete_stored_tool_tip_idempotent(self, harness):
        view = await harness.service.delete_stored_tool_tip()
        assert view["tool_tip"] is None
        await harness.service.delete_stored_tool_tip()
        assert harness.store.load_tool_tip() is None

    @pytest.mark.asyncio
    async def test_delete_correction_keeps_tool_tip(self, harness):
        """两个缓存独立：删除 ΔR 不影响 t̄ 缓存与落盘。"""
        await harness.service.start(scene_confirmed=True)
        await harness.service.confirm()
        await harness.service.start_tip_calibration(scene_confirmed=True)
        for rx, ry, rz in ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0)):
            harness.robot.pose = _tip_press_pose(rx, ry, rz)
            await harness.service.tip_press()
        await harness.service.tip_confirm()
        await harness.service.delete_stored_correction()
        assert harness.service.current_tool_tip() is not None
        assert harness.store.load_tool_tip() is not None
        assert harness.service.current_correction() is None
