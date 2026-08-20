"""PlacementCorrectionService 状态机 agent 级直测（issue #283）。

此前 762 行的放置校正会话服务只被 tests/gui/test_placement_correction_routes.py
经 FastAPI TestClient 覆盖，而 tests/agent/test_placement_correction.py 只测
placement.py 的数学与 store——_run_automatic 编排、jog 硬边界、confirm 指纹漂移
防护、安全取消的持物分叉、断线宽限取消全部只有 HTTP 级覆盖。

本文件在 agent 级直接注入 fake 依赖驱动状态机，interface 即测试面。重点是
「持物运动中」的安全语义（摩擦点 4a）：gate 配对、marker 落盘、持物/未持物
两条取消分叉——漏一个 release 分支就锁死共享机械臂。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # agent 目录入 sys.path（testkit_data 符号）

from camera_model_testkit import publish_synthetic_model  # noqa: E402
from testkit_data import WAYPOINT_SOURCE_OBS  # noqa: E402

from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.calibration.placement import (  # noqa: E402
    PlacementCorrectionStore,
    PlacementSample,
    RigidCorrection,
)
from embodied_agent.calibration.placement_session import (  # noqa: E402
    ABNORMAL_TRANSLATION_M,
    MOTION_ROTATION_LIMIT_DEG,
    MOTION_TRANSLATION_LIMIT_M,
    PlacementCorrectionError,
    PlacementCorrectionService,
    PlacementSession,
    PlacementStage,
    build_session_view,
    build_status_view,
)
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.operation_gate import RobotOperationGate  # noqa: E402
from embodied_agent.vision.models import BlockObject, TrayObject  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402


def _camera_store(tmp_path) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore（#590 全局模型单指纹）。"""
    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    publish_synthetic_model(store)
    return store


SOURCE_POSE = RobotPose(x=0.30, y=0.10, z=0.25)
TARGET_POSE = RobotPose(x=0.50, y=-0.05, z=0.25)
# 托盘理论放置位姿（compute_raw_place_target 的 fake 输出）
RAW_PLACE = RobotPose(x=0.50, y=-0.05, z=0.06)


class FakeRobot:
    """状态驱动 fake：jog 经 motion 改位姿，get_pose 读回（与生产同构：真值来自机器人）。"""

    def __init__(self, *, probe_ok: bool = True):
        self.pose = SOURCE_POSE
        self.released = False
        self.probe_ok = probe_ok
        self.profiles: list[tuple[str, str]] = []

    async def get_pose(self):
        return self.pose

    async def probe(self):
        return self.probe_ok

    async def release(self):
        self.released = True
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "waypoint": name, "ok": True, "reason": None} for name in names]

    def compute_raw_place_target(self, target):
        return RAW_PLACE

    async def goto_waypoint(self, name, speed_gear=None):
        self.profiles.append(("goto_waypoint", speed_gear))
        self.pose = SOURCE_POSE if name == WAYPOINT_SOURCE_OBS else TARGET_POSE
        return True

    async def pick_at(self, target, speeds=None):
        self.profiles.append(("pick_at", speeds.hover))
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.profiles.append(("move_line_to", speed_gear))
        self.pose = pose
        return True

    async def move_rel(self, dx, dy, dz, speed_gear="MEDIUM"):
        self.profiles.append(("move_rel", speed_gear))
        self.pose = replace(self.pose, x=self.pose.x + dx, y=self.pose.y + dy, z=self.pose.z + dz)
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear="MEDIUM"):
        self.profiles.append(("rotate_rel", speed_gear))
        quaternion = rpy_to_quaternion(self.pose.rx + droll, self.pose.ry + dpitch, self.pose.rz + dyaw)
        self.pose = replace(
            self.pose,
            qw=quaternion[0],
            qx=quaternion[1],
            qy=quaternion[2],
            qz=quaternion[3],
        )
        return True


class FakeMotion:
    """记录运动调用序列；jog_* 与 ascend/safe_ascend 同步改 robot 位姿。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot
        self.calls: list[str] = []

    async def move_to_source_observation(self):
        self.calls.append("source_obs")
        self._robot.pose = SOURCE_POSE
        return True

    async def move_to_target_observation(self):
        self.calls.append("target_obs")
        self._robot.pose = TARGET_POSE
        return True

    async def pick_block(self, target):
        self.calls.append("pick")
        return True

    async def move_to_place_hover(self, pose):
        self.calls.append("hover")
        self._robot.pose = pose
        return True

    async def move_near_tray(self, pose):
        self.calls.append("approach")
        self._robot.pose = pose
        return True

    async def jog_translation(self, dx, dy, dz):
        self.calls.append("jog_t")
        pose = self._robot.pose
        self._robot.pose = pose.__class__(
            x=pose.x + dx,
            y=pose.y + dy,
            z=pose.z + dz,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )
        return True

    async def jog_rotation(self, droll, dpitch, dyaw):
        self.calls.append("jog_r")
        pose = self._robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self._robot.pose = pose.__class__(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return True

    async def ascend_after_release(self, pose):
        self.calls.append("ascend_after_release")
        self._robot.pose = pose
        return True

    async def safe_ascend(self, pose):
        self.calls.append("safe_ascend")
        self._robot.pose = pose
        return True


class FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


class FakeVision:
    def __init__(self, *, block_found=True, tray_found=True, probe_ok=True, image_dir=None):
        self.block_found = block_found
        self.tray_found = tray_found
        self.probe_ok = probe_ok
        self._image_dir = image_dir

    async def probe(self):
        return self.probe_ok

    def _image(self, name):
        if self._image_dir is None:
            return None
        path = self._image_dir / name
        path.write_bytes(b"\xff\xd8\xff\xd9")  # 最小 JPEG 骨架：证据复制只需可读文件
        return str(path)

    def _result(self, obj, image_name):
        return SimpleNamespace(
            selected=obj,
            candidates=[SimpleNamespace(excluded=False, selected=obj is not None, obj=obj, pixel={"u": 1, "v": 2})],
            selection_reason="first_available" if obj is not None else "not_found",
            image_path=self._image(image_name),
            plane=None,
            color_profile="calibrated",
            calibration_pose=None,
            capture_pose=None,
            displacement_xy_m=(0.0, 0.0),
        )

    async def find_block_detailed(self, color, pose, *, waypoint, layer=None):
        block = (
            BlockObject(x=0.30, y=0.10, z=0.05, angle=1.0, capture_pose=SOURCE_POSE, color=color)
            if self.block_found
            else None
        )
        return self._result(block, "block.jpg")

    async def find_tray_detailed(self, color, pose, *, waypoint, layer=None, purpose=None):
        tray = (
            TrayObject(x=0.50, y=-0.05, z=0.06, angle=0.5, capture_pose=TARGET_POSE, color=color)
            if self.tray_found
            else None
        )
        return self._result(tray, "tray.jpg")


class Harness:
    def __init__(self, service, robot, motion, vision, camera_store, gate, store):
        self.service = service
        self.robot = robot
        self.motion = motion
        self.vision = vision
        self.camera_store = camera_store
        self.gate = gate
        self.store = store

    async def reach_manual(self):
        await self.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert self.service.session_view()["stage"] == PlacementStage.MANUAL.value


def _build(
    tmp_path,
    *,
    robot_probe_ok=True,
    robot=None,
    motion=None,
    store=None,
    motion_manager=None,
    **vision_kwargs,
):
    img_dir = tmp_path / "images"
    img_dir.mkdir(exist_ok=True)
    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"
    cfg.release_settle_s = 0.0
    robot = robot or FakeRobot(probe_ok=robot_probe_ok)
    motion = motion or FakeMotion(robot)
    vision = FakeVision(image_dir=img_dir, **vision_kwargs)
    camera_store = _camera_store(tmp_path)
    gate = RobotOperationGate()
    store = store or PlacementCorrectionStore(calibration_root=tmp_path / "calib")
    service = PlacementCorrectionService(
        robot=robot,
        vision=vision,
        camera_model_store=camera_store,
        store=store,
        config=cfg,
        motion=motion_manager or FakeMotionManager(motion),
        is_task_busy=lambda: False,
        operation_gate=gate,
    )
    return Harness(service, robot, motion, vision, camera_store, gate, store)


@pytest.fixture
def harness(tmp_path):
    return _build(tmp_path)


class TestStart:
    @pytest.mark.asyncio
    async def test_automatic_reaches_manual_and_persists_marker(self, harness):
        view = await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert view["stage"] == PlacementStage.MANUAL.value
        assert view["step"] == "manual"
        assert view["held"] is True
        # 运动序列：源区 → 抓取 → 目标区 → hover → 贴近
        assert harness.motion.calls == ["source_obs", "pick", "target_obs", "hover", "approach"]
        # 持物中 marker 必须在盘上（后端被杀后能进恢复态）
        assert harness.store.load_session_marker()["held"] is True

    @pytest.mark.asyncio
    async def test_scene_unconfirmed_rejected_and_gate_released(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=False)
        assert exc.value.reason == "scene_unconfirmed"
        assert harness.service.session_view()["stage"] == PlacementStage.IDLE.value
        # 预检失败必须归还 gate，否则共享机械臂永久锁死
        assert harness.gate.owner is None

    @pytest.mark.asyncio
    async def test_second_start_rejected_while_active(self, harness):
        await harness.reach_manual()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="蓝", tray_color="绿", scene_confirmed=True)
        assert exc.value.reason == "session_not_idle"

    @pytest.mark.asyncio
    async def test_block_not_found_triggers_safe_cancel(self, tmp_path):
        harness = _build(tmp_path, block_found=False)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "block_not_found"
        # 未吸取（hold_uncertain 未置位前失败）→ 回 IDLE 并归还 gate
        assert harness.service.session_view()["stage"] == PlacementStage.IDLE.value
        assert harness.gate.owner is None

    @pytest.mark.asyncio
    async def test_tray_not_found_after_pick_requires_recovery(self, tmp_path):
        harness = _build(tmp_path, tray_found=False)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "tray_not_found"
        # 已吸取后失败：保持吸附并进恢复态（不自动释放可能持物）
        assert harness.service.session_view()["stage"] == PlacementStage.RECOVERY_REQUIRED.value
        assert harness.store.load_session_marker()["held"] is True
        # 恢复态仍占用机械臂，直至人工确认
        assert harness.service.is_active() is True

    @pytest.mark.asyncio
    async def test_robot_offline_rejected(self, tmp_path):
        harness = _build(tmp_path, robot_probe_ok=False)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "robot_unavailable"
        assert harness.gate.owner is None

    @pytest.mark.asyncio
    async def test_cancel_during_automatic_waits_atomic_motion_then_keeps_suction(self, tmp_path):
        robot = FakeRobot()

        class BlockingMotion(FakeMotion):
            def __init__(self, boundary):
                super().__init__(boundary)
                self.target_motion_started = asyncio.Event()
                self.target_motion_release = asyncio.Event()

            async def move_to_target_observation(self):
                self.calls.append("target_obs")
                self.target_motion_started.set()
                await self.target_motion_release.wait()
                self._robot.pose = TARGET_POSE
                return True

        motion = BlockingMotion(robot)
        harness = _build(tmp_path, robot=robot, motion=motion)
        starting = asyncio.create_task(harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True))
        await motion.target_motion_started.wait()
        cancelling = asyncio.create_task(harness.service.cancel())
        await asyncio.sleep(0)
        motion.target_motion_release.set()

        with pytest.raises(PlacementCorrectionError, match="安全取消"):
            await starting
        cancelled = await cancelling
        assert cancelled["stage"] == PlacementStage.RECOVERY_REQUIRED.value
        assert harness.robot.released is False
        assert "hover" not in harness.motion.calls


class TestJog:
    @pytest.mark.asyncio
    async def test_translation_step_moves_and_reports_remaining(self, harness):
        await harness.reach_manual()
        view = await harness.service.jog(axis="x", direction=1, translation_step_mm=0.5, rotation_step_deg=0.5)
        assert harness.motion.calls[-1] == "jog_t"
        remaining = view["boundary_remaining"]["translation_mm"]
        assert remaining == pytest.approx(MOTION_TRANSLATION_LIMIT_M * 1000.0 - 0.5, abs=1e-6)

    @pytest.mark.asyncio
    async def test_rotation_step_consumes_rotation_budget(self, harness):
        await harness.reach_manual()
        view = await harness.service.jog(axis="yaw", direction=1, translation_step_mm=0.5, rotation_step_deg=2.0)
        assert harness.motion.calls[-1] == "jog_r"
        assert view["boundary_remaining"]["rotation_deg"] == pytest.approx(MOTION_ROTATION_LIMIT_DEG - 2.0, abs=1e-6)

    @pytest.mark.asyncio
    async def test_translation_boundary_rejects_step_and_keeps_pose(self, harness):
        await harness.reach_manual()
        # 连推 10mm × 3 到边界，第 4 步应被拒
        for _ in range(3):
            await harness.service.jog(axis="x", direction=1, translation_step_mm=10.0, rotation_step_deg=0.5)
        before = harness.robot.pose
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.jog(axis="x", direction=1, translation_step_mm=10.0, rotation_step_deg=0.5)
        assert exc.value.reason == "motion_limit"
        # 拒绝该步并保持当前位姿（硬边界不可绕过）
        assert harness.robot.pose is before

    @pytest.mark.asyncio
    async def test_rotation_boundary_rejects_step(self, harness):
        await harness.reach_manual()
        for _ in range(3):
            await harness.service.jog(axis="yaw", direction=1, translation_step_mm=0.5, rotation_step_deg=5.0)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.jog(axis="yaw", direction=1, translation_step_mm=0.5, rotation_step_deg=5.0)
        assert exc.value.reason == "motion_limit"

    @pytest.mark.asyncio
    async def test_invalid_step_and_axis_and_direction_rejected(self, harness):
        await harness.reach_manual()
        with pytest.raises(PlacementCorrectionError, match="无效的平移步长"):
            await harness.service.jog(axis="x", direction=1, translation_step_mm=0.3, rotation_step_deg=0.5)
        with pytest.raises(PlacementCorrectionError, match="无效的旋转步长"):
            await harness.service.jog(axis="yaw", direction=1, translation_step_mm=0.5, rotation_step_deg=0.3)
        with pytest.raises(PlacementCorrectionError, match="axis 必须"):
            await harness.service.jog(axis="w", direction=1, translation_step_mm=0.5, rotation_step_deg=0.5)
        with pytest.raises(PlacementCorrectionError, match="direction"):
            await harness.service.jog(axis="x", direction=0, translation_step_mm=0.5, rotation_step_deg=0.5)

    @pytest.mark.asyncio
    async def test_jog_rejected_outside_manual(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.jog(axis="x", direction=1, translation_step_mm=0.5, rotation_step_deg=0.5)
        assert exc.value.reason == "wrong_stage"


class TestConfirm:
    @pytest.mark.asyncio
    async def test_confirm_saves_sample_releases_and_completes(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=1.0, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        assert view["stage"] == PlacementStage.COMPLETE.value
        assert view["held"] is False
        assert harness.robot.released is True
        assert harness.motion.calls[-1] == "ascend_after_release"
        # 样本落盘且成为生效样本
        assert len(harness.store.load_samples()) == 1
        assert harness.service.current_correction().distance_m > 0.0
        # marker 清除 + gate 归还
        assert harness.store.load_session_marker() is None
        assert harness.gate.owner is None

    @pytest.mark.asyncio
    async def test_fingerprint_drift_during_session_rejected(self, harness):
        await harness.reach_manual()
        # 会话期间标定被换（另一页重标，#590 全局模型单指纹）：重发布模型 → 新指纹
        publish_synthetic_model(harness.camera_store)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm()
        assert exc.value.reason == "homography_changed"
        # 样本不得落盘，会话停在 manual 等安全取消
        assert harness.store.load_samples() == []
        assert harness.service.session_view()["stage"] == PlacementStage.MANUAL.value

    @pytest.mark.asyncio
    async def test_soft_limit_blocks_confirm(self, harness):
        await harness.reach_manual()
        pose = harness.robot.pose
        harness.robot.pose = pose.__class__(
            x=pose.x,
            y=pose.y,
            z=harness.service._config.z_lower_m - 0.001,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm()
        assert exc.value.reason == "soft_limit"
        assert harness.store.load_samples() == []

    @pytest.mark.asyncio
    async def test_large_deviation_marked_abnormal_but_still_saved(self, harness):
        await harness.reach_manual()
        # 推到异常线以外（10mm）：标记 abnormal 但不拦截保存
        for _ in range(2):
            await harness.service.jog(axis="x", direction=1, translation_step_mm=10.0, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        sample = view["sample"]
        assert sample["status"]["abnormal"] is True
        assert sample["status"]["active"] is True
        assert harness.store.load_samples()[0].abnormal is True

    @pytest.mark.asyncio
    async def test_abnormal_threshold_not_tripped_by_small_jog(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=0.5, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        assert 0.0005 < ABNORMAL_TRANSLATION_M  # 前提：0.5mm 在异常线内
        assert view["sample"]["status"]["abnormal"] is False

    @pytest.mark.asyncio
    async def test_confirm_rejected_outside_manual(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm()
        assert exc.value.reason == "wrong_stage"

    @pytest.mark.asyncio
    async def test_sample_write_failure_keeps_object_held_at_current_pose(self, tmp_path):
        class FailingStore(PlacementCorrectionStore):
            def save_sample(self, sample):
                raise OSError("模拟原子写入失败")

        store = FailingStore(calibration_root=tmp_path / "calib")
        harness = _build(tmp_path, store=store)
        await harness.reach_manual()
        pose_before = harness.robot.pose

        with pytest.raises(OSError, match="原子写入失败"):
            await harness.service.confirm()

        assert harness.robot.released is False
        assert harness.robot.pose == pose_before
        assert store.load_samples() == []
        assert not list(store.evidence_dir.glob("*"))


class TestCancelAndRecovery:
    @pytest.mark.asyncio
    async def test_cancel_while_holding_enters_recovery_and_keeps_gate(self, harness):
        await harness.reach_manual()
        view = await harness.service.cancel()
        assert view["stage"] == PlacementStage.RECOVERY_REQUIRED.value
        assert view["step"] == "cancelled_holding"
        # 持物：保持吸附抬升，marker 留盘，gate 不归还（现场还挂着块）
        assert harness.robot.released is False
        assert harness.store.load_session_marker()["held"] is True
        assert harness.gate.owner == "placement"

    @pytest.mark.asyncio
    async def test_end_session_requires_recovery_confirmation(self, harness):
        await harness.reach_manual()
        await harness.service.cancel()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.end_session(recovery_confirmed=False)
        assert exc.value.reason == "recovery_confirmation_required"
        # 确认后才放行，并归还 gate
        await harness.service.end_session(recovery_confirmed=True)
        assert harness.service.session_view()["stage"] == PlacementStage.IDLE.value
        assert harness.store.load_session_marker() is None
        assert harness.gate.owner is None

    @pytest.mark.asyncio
    async def test_end_session_rejected_while_holding_active(self, harness):
        await harness.reach_manual()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.end_session(recovery_confirmed=True)
        assert exc.value.reason == "session_active"

    @pytest.mark.asyncio
    async def test_continue_session_requires_complete_stage(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.continue_session()
        assert exc.value.reason == "wrong_stage"

    @pytest.mark.asyncio
    async def test_continue_session_after_confirm_returns_to_idle(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=1.0, rotation_step_deg=0.5)
        await harness.service.confirm()
        status = await harness.service.continue_session()
        assert status["session"]["stage"] == PlacementStage.IDLE.value
        # 上一条样本仍在（采集循环：继续采集下一条）
        assert len(status["samples"]) == 1

    @pytest.mark.asyncio
    async def test_recovery_stage_restored_from_marker_on_construction(self, tmp_path):
        """后端被杀重启：marker 在盘上 → 构造即进恢复态并抢占 gate。"""
        first = _build(tmp_path)
        await first.reach_manual()
        assert first.store.load_session_marker() is not None

        # 同一 calibration_root 新建服务实例 = 后端重启
        gate = RobotOperationGate()
        robot = FakeRobot()
        motion = FakeMotion(robot)
        cfg = AppConfig(_env_file=None)
        cfg.vision_backend = "opencv"
        restarted = PlacementCorrectionService(
            robot=robot,
            vision=FakeVision(image_dir=tmp_path / "images"),
            camera_model_store=_camera_store(tmp_path),
            store=PlacementCorrectionStore(calibration_root=tmp_path / "calib"),
            config=cfg,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            operation_gate=gate,
        )
        view = restarted.session_view()
        assert view["stage"] == PlacementStage.RECOVERY_REQUIRED.value
        assert view["step"] == "backend_restarted"
        assert view["held"] is True
        # 恢复态抢占 gate：正式任务不得在现场未恢复时启动
        assert gate.owner == "placement"


class TestDisconnectGrace:
    @pytest.mark.asyncio
    async def test_disconnect_cancels_after_grace(self, harness):
        await harness.reach_manual()
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.01)
        timer = harness.service._disconnect_task
        assert timer is not None
        await timer  # 等宽限到期 + 自动取消执行完（任务完成即同步点，替代固定 sleep）
        # 无人看守的持物会话自动安全取消 → 恢复态
        assert harness.service.session_view()["stage"] == PlacementStage.RECOVERY_REQUIRED.value

    @pytest.mark.asyncio
    async def test_reconnect_within_grace_keeps_session(self, harness):
        await harness.reach_manual()
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.2)
        timer = harness.service._disconnect_task
        harness.service.client_connected("sid-2")  # 宽限内回来：取消宽限定时器
        with pytest.raises(asyncio.CancelledError):
            await timer  # 取消已送达（任务未起跑即被取消）：到期也不会再触发取消
        assert harness.service._disconnect_task is None
        assert harness.service.session_view()["stage"] == PlacementStage.MANUAL.value

    @pytest.mark.asyncio
    async def test_disconnect_ignored_when_idle(self, harness):
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.01)
        # IDLE 下断连同步忽略：不排定时器（无定时器即无副作用可等，替代固定 sleep 观察）
        assert harness.service._disconnect_task is None
        assert harness.service.session_view()["stage"] == PlacementStage.IDLE.value


class TestMutationGuards:
    @pytest.mark.asyncio
    async def test_sample_mutation_rejected_during_holding_session(self, harness):
        await harness.reach_manual()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.set_approach_margin(3.0)
        assert exc.value.reason == "session_active"
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.delete_sample("whatever", confirmed=True)
        assert exc.value.reason == "session_active"

    @pytest.mark.asyncio
    async def test_delete_requires_confirmation(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.delete_sample("whatever", confirmed=False)
        assert exc.value.reason == "confirmation_required"

    @pytest.mark.asyncio
    async def test_stale_sample_cannot_be_reactivated(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=1.0, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        sample_id = view["sample"]["id"]
        await harness.service.continue_session()
        # 基础标定变更后旧样本失效，不得重新启用
        publish_synthetic_model(harness.camera_store)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.set_sample_activation(sample_id, active=True)
        assert exc.value.reason == "stale_sample"


class TestCorrectionSnapshot:
    @pytest.mark.asyncio
    async def test_identity_correction_without_samples(self, harness):
        assert harness.service.current_correction() == RigidCorrection()

    @pytest.mark.asyncio
    async def test_deactivated_sample_leaves_effective_set(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=1.0, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        sample_id = view["sample"]["id"]
        await harness.service.continue_session()
        assert harness.service.current_correction().distance_m > 0.0
        await harness.service.set_sample_activation(sample_id, active=False)
        # 停用后回到单位校正（生效样本集为空）
        assert harness.service.current_correction() == RigidCorrection()

    @pytest.mark.asyncio
    async def test_status_view_reads_cached_correction_until_refresh(self, harness):
        """issue #399 语义锁定：status_view 读内存快照不再现算——磁盘被绕过服务
        直写时页面保持快照，等 refresh_current_correction（confirm/启停/删除/层发布等
        既有时机）后才看到新值。"""
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=1.0, rotation_step_deg=0.5)
        view = await harness.service.confirm()
        sample_id = view["sample"]["id"]
        await harness.service.continue_session()
        assert harness.service.status_view()["current_correction"]["distance_mm"] > 0.0
        # 绕过服务直写 store 删除样本（模拟磁盘被外部改动）：缓存不失效，页面保持快照
        assert harness.store.delete_sample(sample_id)
        assert harness.service.status_view()["current_correction"]["distance_mm"] > 0.0
        # refresh 后才看到新值
        harness.service.refresh_current_correction()
        assert harness.service.status_view()["current_correction"]["distance_mm"] == 0.0


class TestViewPureFunctions:
    """build_session_view/build_status_view 纯函数独立单测（issue #423）：不建服务即可组装。"""

    def test_session_view_computes_live_correction_and_boundary(self):
        approach = RobotPose(x=0.50, y=-0.05, z=0.06)
        session = PlacementSession(
            stage=PlacementStage.MANUAL,
            step="manual",
            block_color="红",
            tray_color="黄",
            held=True,
            raw_pose=approach,
            approach_pose=approach,
            current_pose=replace(approach, x=approach.x + 0.002),
        )
        view = build_session_view(
            session,
            current_pose=None,
            cached_correction=RigidCorrection(),
            cached_effective_corrections=(),
        )
        assert view["stage"] == "manual"
        assert view["held"] is True
        # 实时校正/手动位移 = 当前位姿对基准的相对校正（2mm 平移，模长与参考系无关）
        assert view["live_correction"]["distance_mm"] == pytest.approx(2.0)
        assert view["manual_motion"]["distance_mm"] == pytest.approx(2.0)
        # 边界余量 = 30mm 会话硬边界 − 已用 2mm
        assert view["boundary_remaining"]["translation_mm"] == pytest.approx(28.0)
        assert view["abnormal_now"] is False  # 2mm < 10mm 异常线

    def test_session_view_flags_abnormal_beyond_threshold(self):
        approach = RobotPose(x=0.50, y=-0.05, z=0.06)
        session = PlacementSession(
            raw_pose=approach,
            approach_pose=approach,
            current_pose=replace(approach, x=approach.x + 0.02),
        )
        view = build_session_view(
            session, current_pose=None, cached_correction=RigidCorrection(), cached_effective_corrections=()
        )
        assert view["abnormal_now"] is True  # 20mm > ABNORMAL_TRANSLATION_M

    def test_idle_session_view_is_identity(self):
        view = build_session_view(
            PlacementSession(), current_pose=None, cached_correction=RigidCorrection(), cached_effective_corrections=()
        )
        assert view["live_correction"]["distance_mm"] == 0.0
        assert view["predicted_correction"]["distance_mm"] == 0.0
        assert view["sample"] is None
        assert view["boundary_remaining"]["translation_mm"] == pytest.approx(MOTION_TRANSLATION_LIMIT_M * 1000.0)

    def test_status_view_marks_effective_by_fingerprint_match(self):
        fingerprints = {WAYPOINT_SOURCE_OBS: "fp1"}
        pose = RobotPose(x=0.5, y=0.0, z=0.06)
        matched = PlacementSample.create(
            block_color="红",
            tray_color="黄",
            layer_fingerprints=fingerprints,
            raw_pose=pose,
            approach_pose=pose,
            actual_pose=pose,
            correction=RigidCorrection(),
            abnormal=False,
            active=True,
            evidence={},
        )
        stale = PlacementSample.create(
            block_color="红",
            tray_color="蓝",
            layer_fingerprints={WAYPOINT_SOURCE_OBS: "fp_old"},
            raw_pose=pose,
            approach_pose=pose,
            actual_pose=pose,
            correction=RigidCorrection(),
            abnormal=False,
            active=True,
            evidence={},
        )
        view = build_status_view(
            PlacementSession(),
            cached_correction=RigidCorrection(),
            cached_effective_corrections=(),
            fingerprints=fingerprints,
            samples=[matched, stale],
            settings={"approach_margin_mm": 3.0},
        )
        assert view["samples"][0]["calibration_valid"] is True
        assert view["samples"][0]["effective"] is True
        assert view["samples"][1]["calibration_valid"] is False
        assert view["samples"][1]["effective"] is False
        assert view["uncalibrated_warning"] is False
        assert view["settings"] == {"approach_margin_mm": 3.0}
        assert view["session"]["stage"] == PlacementStage.IDLE.value


class TestMotionConfigurationSnapshot:
    @pytest.mark.asyncio
    async def test_session_keeps_snapshot_until_confirm(self, tmp_path):
        robot = FakeRobot()
        repository = MotionConfigurationRepository.create(tmp_path / "motion_assignments.json")
        harness = _build(
            tmp_path,
            robot=robot,
            motion_manager=MotionManager(repository, robot),
        )

        await harness.reach_manual()
        current = repository.load()
        assignments = dict(current.assignments)
        assignments[MotionActionId.PLACEMENT_TRANSLATION_JOG.value] = "SLOW"
        repository.save(assignments, expected_revision=current.revision)

        await harness.service.jog(axis="x", direction=1, translation_step_mm=0.1, rotation_step_deg=0.5)
        assert robot.profiles[-1] == ("move_rel", "VERY_SLOW")

        await harness.service.confirm()
        await harness.service.continue_session()
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=0.1, rotation_step_deg=0.5)
        assert robot.profiles[-1] == ("move_rel", "SLOW")
