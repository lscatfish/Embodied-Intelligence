"""吸盘垂直度标定（issue #268 / #254）：倾斜数学、存储、会话服务。"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from embodied_agent.calibration.placement import (
    RigidCorrection,
    apply_correction,
    quaternion_angle_deg,
    rotate_vector,
)
from embodied_agent.calibration.verticality import (
    VerticalityStore,
    measure_tilt_correction,
)
from embodied_agent.calibration.verticality_session import (
    VerticalityCalibrationError,
    VerticalityCalibrationService,
    VerticalityStage,
)
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion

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
        store.save(correction, reference={"waypoint": "source_area_obs", "rx_deg": 177.0, "ry_deg": 1.0})
        restored = store.load()
        assert restored is not None
        assert quaternion_angle_deg(restored.quaternion, correction.quaternion) == pytest.approx(0.0, abs=1e-9)
        first = store.fingerprint()
        assert first
        store.save(RigidCorrection(), reference={"waypoint": "source_area_obs", "rx_deg": 177.0, "ry_deg": 1.0})
        assert store.fingerprint() != first  # 内容变化 → 指纹变化（失效链触发依据）

    def test_delete(self, tmp_path):
        store = VerticalityStore(calibration_root=tmp_path)
        store.save(RigidCorrection(), reference={"waypoint": "source_area_obs", "rx_deg": 177.0, "ry_deg": 1.0})
        store.delete()
        assert store.load() is None
        assert store.fingerprint() is None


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
        return self._pose if name == "source_area_obs" else None


class FakeMotion:
    """旋转点动直接作用于 fake 机械臂位姿（世界系 RPY 加法，同真机 rotate_rel 口径）。"""

    def __init__(self, robot):
        self.robot = robot
        self.rotations: list[tuple] = []

    async def jog_rotation(self, droll, dpitch, dyaw):
        self.rotations.append((droll, dpitch, dyaw))
        pose = self.robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self.robot.pose = RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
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
        from embodied_agent.calibration.placement import resolve_layer_fingerprints

        store = VerticalityStore(calibration_root=tmp_path)

        class _FakeCatalog:
            def inspect(self, waypoint):
                class _View:
                    def scope(self, purpose=None):
                        class _Scope:
                            def resolve(self):
                                return SimpleNamespace(fingerprint=f"fp_{waypoint}_{purpose}")

                        return _Scope()

                return _View()

        without = resolve_layer_fingerprints(_FakeCatalog(), verticality_fingerprint=store.fingerprint())
        assert "verticality" not in without  # 未标定：键缺省，旧样本不受影响
        store.save(RigidCorrection(), reference={"waypoint": "source_area_obs"})
        with_v = resolve_layer_fingerprints(_FakeCatalog(), verticality_fingerprint=store.fingerprint())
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
