# SPDX-License-Identifier: Apache-2.0
"""PlacementCorrectionService 状态机 agent 级直测（issue #283）。

此前 762 行的放置校正会话服务只被 tests/gui/test_placement_correction_routes.py
经 FastAPI TestClient 覆盖，而 test_placement_correction.py 只测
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

import pytest

# 跨目录导入测试工具（tests/vision 与 tests/agent 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))  # agent 目录入 sys.path（testkit_data 符号）

from camera_model_testkit import publish_synthetic_model  # noqa: E402
from step_testkit import (  # noqa: E402
    PLACEMENT_SOURCE_POSE,
    PLACEMENT_TARGET_POSE,
    FakeMultiview,
    FakePlacementMotion,
    FakePlacementMotionManager,
    FakePlacementRobot,
    FakePlacementVision,
)
from testkit_data import WAYPOINT_SOURCE_OBS  # noqa: E402

from embodied_agent.calibration.placement.correction import (  # noqa: E402
    PlacementCorrectionStore,
    PlacementSample,
)
from embodied_agent.calibration.placement.session import (  # noqa: E402
    ABNORMAL_TRANSLATION_M,
    MOTION_ROTATION_LIMIT_DEG,
    MOTION_TRANSLATION_LIMIT_M,
    PLACEMENT_SEQUENCE,
    PlacementCorrectionError,
    PlacementCorrectionService,
    PlacementSession,
    build_session_view,
    build_status_view,
)
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.motion_hub import MotionControlHub  # noqa: E402
from embodied_agent.vision.service import assemble_pick_target  # noqa: E402
from robot_protocol.compensation_math import RigidCorrection  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402


def _camera_store(tmp_path) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore（#590 全局模型单指纹）。"""
    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    publish_synthetic_model(store)
    return store


class _MultiviewPlacementVision(FakePlacementVision):
    """多目逐实例高度（issue #1332）：build_pick_target 吃 BlockMeasurement，走生产单点。

    step_testkit 的 FakePlacementVision.build_pick_target 仍是旧签名（台面存档 seam），
    多目迁移后输入为逐实例测量，此处按新签名覆盖（公式不复制）。
    """

    def build_pick_target(self, measurement, *, press_m):
        return assemble_pick_target(measurement, press_m=press_m)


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
        assert self.service.session_view()["stage"] == "manual"


def _build(
    tmp_path,
    *,
    robot_probe_ok=True,
    robot=None,
    motion=None,
    vision=None,
    store=None,
    motion_manager=None,
    multiview=None,
    **vision_kwargs,
):
    img_dir = tmp_path / "images"
    img_dir.mkdir(exist_ok=True)
    block_evidence = img_dir / "00_block.jpeg"
    block_evidence.write_bytes(bytes([0xFF, 0xD8, 0xFF]) + b"block")
    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"
    cfg.release_settle_s = 0.0
    robot = robot or FakePlacementRobot(probe_ok=robot_probe_ok)
    motion = motion or FakePlacementMotion(robot)
    vision = vision or _MultiviewPlacementVision(image_dir=img_dir, **vision_kwargs)
    camera_store = _camera_store(tmp_path)
    gate = MotionControlHub()
    store = store or PlacementCorrectionStore(calibration_root=tmp_path / "calib")
    service = PlacementCorrectionService(
        robot=robot,
        vision=vision,
        camera_model_store=camera_store,
        store=store,
        config=cfg,
        motion=motion_manager or FakePlacementMotionManager(motion),
        is_task_busy=lambda: False,
        motion_hub=gate,
        # 多目逐实例高度测量（issue #1332）：默认恒 valid 替身，块定位+高度唯一来源
        # （bound_image_path 提供块证据图——教学样本落盘要求源区证据齐全）
        multiview=FakeMultiview(bound_image_path=str(block_evidence)) if multiview is None else multiview,
    )
    return Harness(service, robot, motion, vision, camera_store, gate, store)


@pytest.fixture
def harness(tmp_path):
    return _build(tmp_path)


class TestStart:
    @pytest.mark.asyncio
    async def test_automatic_reaches_manual_and_persists_marker(self, harness):
        view = await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert view["stage"] == "manual"
        assert view["step"] == "manual"
        assert view["held"] is True
        # 运动序列：源区 → 抓取 → 目标区 → hover → 贴近
        assert harness.motion.calls == ["source_obs", "pick", "target_obs", "hover", "approach"]
        # 持物中 marker 必须在盘上（后端被杀后能进恢复态）
        assert harness.store.load_session_marker()["held"] is True

    @pytest.mark.asyncio
    async def test_automatic_pick_presses_down_with_archives(self, tmp_path):
        """教学轮 pick 在多目高度下经公共方法得到含下压目标（issue #637 → #1332 逐实例化）。

        高度唯一来源为多目测量（FakeMultiview 注入 contact_z = 台面触摸 + 块高、
        height_m = 块高，断言数值与旧「台面触摸 + 块高 − grip_press_m（默认 4mm）」一致），
        与生产/补偿学习同一全触摸链（生产单点 assemble_pick_target）。
        """
        vision = _MultiviewPlacementVision(
            image_dir=tmp_path / "images",
            table_touch_z=0.041,
            block_height=0.03,
        )
        harness = _build(
            tmp_path,
            vision=vision,
            multiview=FakeMultiview(contact_z=0.041 + 0.03, height_m=0.03),
        )
        await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert len(harness.motion.picks) == 1
        assert harness.motion.picks[0].z == pytest.approx(0.041 + 0.03 - 0.004)

    @pytest.mark.asyncio
    async def test_scene_unconfirmed_rejected_and_gate_released(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=False)
        assert exc.value.reason == "scene_unconfirmed"
        assert harness.service.session_view()["stage"] == "idle"
        # 预检失败必须归还 gate，否则共享机械臂永久锁死
        assert harness.gate.active is None

    @pytest.mark.asyncio
    async def test_second_start_rejected_while_active(self, harness):
        await harness.reach_manual()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="蓝", tray_color="绿", scene_confirmed=True)
        assert exc.value.reason == "session_not_idle"

    @pytest.mark.asyncio
    async def test_block_not_found_triggers_safe_cancel(self, tmp_path):
        # 块定位与高度统一走多目测量（issue #1332）：质量闸未过 = 旧「源区未检出物块」
        # 语义，reason 为 height_unresolved
        harness = _build(tmp_path, multiview=FakeMultiview(status="invalid"))
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "height_unresolved"
        # 未吸取（hold_uncertain 未置位前失败）→ 回 IDLE 并归还 gate
        assert harness.service.session_view()["stage"] == "idle"
        assert harness.gate.active is None

    @pytest.mark.asyncio
    async def test_tray_not_found_after_pick_requires_recovery(self, tmp_path):
        harness = _build(tmp_path, tray_found=False)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "tray_not_found"
        # 已吸取后失败：保持吸附并进恢复态（不自动释放可能持物）
        assert harness.service.session_view()["stage"] == "recovery_required"
        assert harness.store.load_session_marker()["held"] is True
        # 恢复态仍占用机械臂，直至人工确认
        assert harness.service.is_active() is True

    @pytest.mark.asyncio
    async def test_robot_offline_rejected(self, tmp_path):
        harness = _build(tmp_path, robot_probe_ok=False)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert exc.value.reason == "robot_unavailable"
        assert harness.gate.active is None

    @pytest.mark.asyncio
    async def test_cancel_during_automatic_waits_atomic_motion_then_keeps_suction(self, tmp_path):
        robot = FakePlacementRobot()

        class BlockingMotion(FakePlacementMotion):
            def __init__(self, boundary):
                super().__init__(boundary)
                self.target_motion_started = asyncio.Event()
                self.target_motion_release = asyncio.Event()

            async def move_to_target_observation(self):
                self.calls.append("target_obs")
                self.target_motion_started.set()
                await self.target_motion_release.wait()
                self._robot.pose = PLACEMENT_TARGET_POSE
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
        assert cancelled["stage"] == "recovery_required"
        assert harness.robot.released is False
        assert "hover" not in harness.motion.calls

    @pytest.mark.asyncio
    async def test_cancel_during_start_window_waits_cooperative_exit(self, tmp_path):
        """issue #1045 回归：cancel 落在 start 锁内 start_placement 挂起窗口
        （RUNNING 已置、_runner 未建）时不得走安全取消通道——该通道会在 start
        释放锁后把会话收成 idle，而锁外自动编排因取消标志未置位继续跑完
        （幽灵编排 + {stage:idle, held:true} marker 残留）。分流判定必须在获锁后
        复查：协作取消置标志等编排退出，取消与编排不并发下发机器人指令。"""
        robot = FakePlacementRobot()
        source_motion_started = asyncio.Event()
        source_motion_release = asyncio.Event()

        class BlockingMotion(FakePlacementMotion):
            async def move_to_source_observation(self):
                self.calls.append("source_obs")
                source_motion_started.set()
                await source_motion_release.wait()
                self._robot.pose = PLACEMENT_SOURCE_POSE
                return True

        class BlockingManager(FakePlacementMotionManager):
            """start_placement 受控挂起：制造「lifecycle=RUNNING 而 _runner 未建」的锁内窗口。"""

            def __init__(self, motion):
                super().__init__(motion)
                self.start_called = asyncio.Event()
                self.start_release = asyncio.Event()

            async def start_placement(self):
                self.start_called.set()
                await self.start_release.wait()
                return self._motion

        motion = BlockingMotion(robot)
        manager = BlockingManager(motion)
        harness = _build(tmp_path, robot=robot, motion=motion, motion_manager=manager)
        starting = asyncio.create_task(harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True))
        await manager.start_called.wait()  # start 持锁挂在 start_placement（_runner 未建）
        cancelling = asyncio.create_task(harness.service.cancel())
        await asyncio.sleep(0)  # cancel 完成锁外判定（窗口内为 False）并挂到锁等待队列
        # 放行 start：建 runner → precheck → 释放锁 → 锁外编排首个原子动作（在途挂起）
        # ——cancel 随后获锁，修复前 _safe_cancel 把会话收成 idle 而编排继续跑（幽灵编排）。
        manager.start_release.set()
        await source_motion_started.wait()

        source_motion_release.set()
        with pytest.raises(PlacementCorrectionError, match="安全取消"):
            await starting
        cancelled = await cancelling
        assert cancelled["stage"] == "idle"
        # 协作退出点在首个原子动作之后：无抓取/搬运指令，取消不与编排并发驱动机械臂
        assert motion.calls == ["source_obs"]
        # 终态一致：无 {stage:idle, held:true} 假 marker 残留、gate 归还
        assert harness.store.load_session_marker() is None
        assert harness.gate.active is None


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
        view = await harness.service.confirm_step("manual")
        assert view["stage"] == "complete"
        assert view["held"] is False
        assert harness.robot.released is True
        assert harness.motion.calls[-1] == "ascend_after_release"
        # 样本落盘且成为生效样本
        assert len(harness.store.load_samples()) == 1
        assert harness.service.current_correction().distance_m > 0.0
        # marker 清除 + gate 归还
        assert harness.store.load_session_marker() is None
        assert harness.gate.active is None

    @pytest.mark.asyncio
    async def test_fingerprint_drift_during_session_rejected(self, harness):
        await harness.reach_manual()
        # 会话期间标定被换（另一页重标，#590 全局模型单指纹）：重发布模型 → 新指纹
        publish_synthetic_model(harness.camera_store)
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm_step("manual")
        assert exc.value.reason == "homography_changed"
        # 样本不得落盘，会话停在 manual 等安全取消
        assert harness.store.load_samples() == []
        assert harness.service.session_view()["stage"] == "manual"

    @pytest.mark.asyncio
    async def test_soft_limit_blocks_confirm(self, harness):
        await harness.reach_manual()
        pose = harness.robot.pose
        harness.robot.pose = pose.__class__(
            x=pose.x,
            y=pose.y,
            z=harness.service.z_lower_m - 0.001,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm_step("manual")
        assert exc.value.reason == "soft_limit"
        assert harness.store.load_samples() == []

    @pytest.mark.asyncio
    async def test_large_deviation_marked_abnormal_but_still_saved(self, harness):
        await harness.reach_manual()
        # 推到异常线以外（10mm）：标记 abnormal 但不拦截保存
        for _ in range(2):
            await harness.service.jog(axis="x", direction=1, translation_step_mm=10.0, rotation_step_deg=0.5)
        view = await harness.service.confirm_step("manual")
        sample = view["sample"]
        assert sample["status"]["abnormal"] is True
        assert sample["status"]["active"] is True
        assert harness.store.load_samples()[0].abnormal is True

    @pytest.mark.asyncio
    async def test_abnormal_threshold_not_tripped_by_small_jog(self, harness):
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=0.5, rotation_step_deg=0.5)
        view = await harness.service.confirm_step("manual")
        assert 0.0005 < ABNORMAL_TRANSLATION_M  # 前提：0.5mm 在异常线内
        assert view["sample"]["status"]["abnormal"] is False

    @pytest.mark.asyncio
    async def test_confirm_rejected_outside_manual(self, harness):
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm_step("manual")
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
            await harness.service.confirm_step("manual")

        assert harness.robot.released is False
        assert harness.robot.pose == pose_before
        assert store.load_samples() == []
        assert not list(store.evidence_dir.glob("*"))


class TestCancelAndRecovery:
    @pytest.mark.asyncio
    async def test_cancel_while_holding_enters_recovery_and_keeps_gate(self, harness):
        await harness.reach_manual()
        view = await harness.service.cancel()
        assert view["stage"] == "recovery_required"
        assert view["step"] == "cancelled_holding"
        # 持物：保持吸附抬升，marker 留盘，gate 不归还（现场还挂着块）
        assert harness.robot.released is False
        assert harness.store.load_session_marker()["held"] is True
        assert harness.gate.active == "placement"

    @pytest.mark.asyncio
    async def test_end_session_requires_recovery_confirmation(self, harness):
        await harness.reach_manual()
        await harness.service.cancel()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.end_session(recovery_confirmed=False)
        assert exc.value.reason == "recovery_confirmation_required"
        # 确认后才放行，并归还 gate
        await harness.service.end_session(recovery_confirmed=True)
        assert harness.service.session_view()["stage"] == "idle"
        assert harness.store.load_session_marker() is None
        assert harness.gate.active is None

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
        await harness.service.confirm_step("manual")
        status = await harness.service.continue_session()
        assert status["session"]["stage"] == "idle"
        # 上一条样本仍在（采集循环：继续采集下一条）
        assert len(status["samples"]) == 1

    @pytest.mark.asyncio
    async def test_recovery_stage_restored_from_marker_on_construction(self, tmp_path):
        """后端被杀重启：marker 在盘上 → 构造即进恢复态并抢占 gate。"""
        first = _build(tmp_path)
        await first.reach_manual()
        assert first.store.load_session_marker() is not None

        # 同一 calibration_root 新建服务实例 = 后端重启
        gate = MotionControlHub()
        robot = FakePlacementRobot()
        motion = FakePlacementMotion(robot)
        cfg = AppConfig(_env_file=None)
        cfg.vision_backend = "opencv"
        restarted = PlacementCorrectionService(
            robot=robot,
            vision=FakePlacementVision(image_dir=tmp_path / "images"),
            camera_model_store=_camera_store(tmp_path),
            store=PlacementCorrectionStore(calibration_root=tmp_path / "calib"),
            config=cfg,
            motion=FakePlacementMotionManager(motion),
            is_task_busy=lambda: False,
            motion_hub=gate,
            multiview=FakeMultiview(),
        )
        view = restarted.session_view()
        assert view["stage"] == "recovery_required"
        assert view["step"] == "backend_restarted"
        assert view["held"] is True
        # 恢复态抢占 gate：正式任务不得在现场未恢复时启动
        assert gate.active == "placement"


class TestDisconnectGrace:
    @pytest.mark.asyncio
    async def test_disconnect_cancels_after_grace(self, harness, wait_until):
        await harness.reach_manual()
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.01)
        # 断连即排宽限定时器（公开只读探针，替代直触私有任务）
        assert harness.service.disconnect_pending is True
        # 等宽限到期 + 自动取消执行完：待收尾清空即完成同步点
        # （替代 await 私有任务，issue #791 接口化）
        await wait_until(lambda: not harness.service.disconnect_pending)
        # 无人看守的持物会话自动安全取消 → 恢复态
        assert harness.service.session_view()["stage"] == "recovery_required"

    @pytest.mark.asyncio
    async def test_reconnect_within_grace_keeps_session(self, harness):
        await harness.reach_manual()
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.2)
        # 断连即排宽限定时器（公开只读探针）
        assert harness.service.disconnect_pending is True
        harness.service.client_connected("sid-2")  # 宽限内回来：清空待收尾槽位
        # 原「await timer + pytest.raises(CancelledError)」白盒断言已退役——「取消已送达」
        # 是私有任务机制细节，公开面不再锁死取消机制本身；此处锁三个行为契约：
        #   1) 槽位清空：重连后 disconnect_pending 翻 False；
        #   2) 重连保会话：stage 保持 manual；
        #   3) 无延迟误伤：越过原宽限窗口后会话仍不被残留/延迟取消波及。
        assert harness.service.disconnect_pending is False
        assert harness.service.session_view()["stage"] == "manual"
        # 越过原宽限窗口（grace 0.2s）观测「窗口后无副作用」：正确取消的任务不产生任何
        # 事件可等，故用固定 sleep 跨窗；若实现退化为「不取消仅清槽位 + 守卫被删」的
        # 双重退化，残留任务到点会误伤会话（进 recovery_required），此断言即红
        await asyncio.sleep(0.25)
        assert harness.service.disconnect_pending is False
        assert harness.service.session_view()["stage"] == "manual"

    @pytest.mark.asyncio
    async def test_disconnect_ignored_when_idle(self, harness):
        harness.service.client_connected("sid-1")
        harness.service.client_disconnected("sid-1", grace_seconds=0.01)
        # IDLE 下断连同步忽略：不排定时器（无定时器即无副作用可等，替代固定 sleep 观察）
        assert harness.service.disconnect_pending is False
        assert harness.service.session_view()["stage"] == "idle"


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
        view = await harness.service.confirm_step("manual")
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
        view = await harness.service.confirm_step("manual")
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
        view = await harness.service.confirm_step("manual")
        sample_id = view["sample"]["id"]
        await harness.service.continue_session()
        assert harness.service.status_view()["current_correction"]["distance_mm"] > 0.0
        # 绕过服务直写 store 删除样本（模拟磁盘被外部改动）：缓存不失效，页面保持快照
        assert harness.store.delete_sample(sample_id)
        assert harness.service.status_view()["current_correction"]["distance_mm"] > 0.0
        # refresh 后才看到新值
        harness.service.refresh_current_correction()
        assert harness.service.status_view()["current_correction"]["distance_mm"] == 0.0


class TestPlacementSequence:
    """序列引擎形态（issue #672 期 3 PR-C）：两步序列聚合、stage 游标派生、marker 语义、恢复态无序列。"""

    @pytest.mark.asyncio
    async def test_start_drives_automatic_step_into_manual(self, harness):
        """start 建序列并驱动 automatic 步（自动编排）进入 manual 步：stage 由游标
        派生（automatic → manual，与旧 stage 词表一致），sequence 聚合含两步中文
        显示名（前端步骤条数据源）。"""
        view = await harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True)
        assert view["stage"] == "manual"
        assert view["current"] == "manual"
        assert [(s["id"], s["label"]) for s in view["sequence"]] == [
            ("automatic", "自动抓放"),
            ("manual", "人工微调"),
        ]
        assert [s["state"] for s in view["sequence"]] == ["done", "active"]

    @pytest.mark.asyncio
    async def test_manual_marker_stage_matches_legacy_semantics(self, harness):
        """进入 manual 的 marker 语义逐位保持：stage=manual（游标派生，原 session.stage.value 同值）。"""
        await harness.reach_manual()
        marker = harness.store.load_session_marker()
        assert marker == {"stage": "manual", "held": True, "block_color": "红", "tray_color": "黄"}

    @pytest.mark.asyncio
    async def test_cancel_holding_marker_stage_is_recovery(self, harness):
        """持物取消的 marker 语义逐位保持：stage=recovery_required（恢复态包裹在序列之外，
        原实现在 stage 赋值后 persist，同值）。"""
        await harness.reach_manual()
        view = await harness.service.cancel()
        assert view["stage"] == "recovery_required"
        assert harness.store.load_session_marker() == {
            "stage": "recovery_required",
            "held": True,
            "block_color": "红",
            "tray_color": "黄",
        }
        # 恢复态无序列：聚合为空、步骤端点拒绝（不进序列）
        assert view["sequence"] == [] and view["current"] is None
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm_step("manual")
        assert exc.value.reason == "wrong_stage"

    @pytest.mark.asyncio
    async def test_confirm_completes_sequence_and_continue_resets(self, harness):
        """manual 步 confirm 后序列全 done、stage=complete；continue 采集下一样本时
        序列清空（新会话从序列头开始）。"""
        await harness.reach_manual()
        view = await harness.service.confirm_step("manual")
        assert view["stage"] == "complete"
        assert view["current"] is None
        assert [s["state"] for s in view["sequence"]] == ["done", "done"]
        status = await harness.service.continue_session()
        assert status["session"]["stage"] == "idle"
        assert status["session"]["sequence"] == []

    @pytest.mark.asyncio
    async def test_required_steps_skip_rejected(self, harness):
        """两步均必需（无产物缺省回退路径）：skip 400 拒绝且游标不动（无可选步，
        按 plane 口径豁免「删除步骤零改动」抽检——删任一必需步流程不成立）。"""
        from embodied_agent.calibration.sequence import CalibrationStep

        await harness.reach_manual()
        assert [step.skippable for step in PLACEMENT_SEQUENCE] == [False, False]
        assert all(issubclass(step, CalibrationStep) for step in PLACEMENT_SEQUENCE)
        with pytest.raises(PlacementCorrectionError, match="不可跳过") as excinfo:
            await harness.service.skip_step("manual")
        assert excinfo.value.status_code == 400
        assert harness.service.session_view()["current"] == "manual"  # 游标不动

    @pytest.mark.asyncio
    async def test_confirm_rejected_while_automatic_active(self, tmp_path):
        """automatic 步活跃（自动编排在途）时确认 manual 步拒绝：wrong_stage（口径同旧实现）。"""
        robot = FakePlacementRobot()
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingVision(_MultiviewPlacementVision):
            async def find_tray_detailed(self, color, pose, *, waypoint, layer=None, purpose=None):
                started.set()
                await release.wait()
                return await super().find_tray_detailed(color, pose, waypoint=waypoint)

        harness = _build(tmp_path, robot=robot, vision=BlockingVision(image_dir=tmp_path / "images"))
        starting = asyncio.create_task(harness.service.start(block_color="红", tray_color="黄", scene_confirmed=True))
        await started.wait()
        with pytest.raises(PlacementCorrectionError) as exc:
            await harness.service.confirm_step("manual")
        assert exc.value.reason == "wrong_stage"
        release.set()
        await starting


class TestViewPureFunctions:
    """build_session_view/build_status_view 纯函数独立单测（issue #423）：不建服务即可组装。"""

    def test_session_view_computes_live_correction_and_boundary(self):
        approach = RobotPose(x=0.50, y=-0.05, z=0.06)
        session = PlacementSession(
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
            stage="manual",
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
            session,
            current_pose=None,
            cached_correction=RigidCorrection(),
            cached_effective_corrections=(),
            stage="manual",
        )
        assert view["abnormal_now"] is True  # 20mm > ABNORMAL_TRANSLATION_M

    def test_idle_session_view_is_identity(self):
        view = build_session_view(
            PlacementSession(),
            current_pose=None,
            cached_correction=RigidCorrection(),
            cached_effective_corrections=(),
            stage="idle",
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
            stage="idle",
        )
        assert view["samples"][0]["calibration_valid"] is True
        assert view["samples"][0]["effective"] is True
        assert view["samples"][1]["calibration_valid"] is False
        assert view["samples"][1]["effective"] is False
        assert view["uncalibrated_warning"] is False
        assert view["settings"] == {"approach_margin_mm": 3.0}
        assert view["session"]["stage"] == "idle"


class TestMotionConfigurationSnapshot:
    @pytest.mark.asyncio
    async def test_session_keeps_snapshot_until_confirm(self, tmp_path):
        robot = FakePlacementRobot()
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

        await harness.service.confirm_step("manual")
        await harness.service.continue_session()
        await harness.reach_manual()
        await harness.service.jog(axis="x", direction=1, translation_step_mm=0.1, rotation_step_deg=0.5)
        assert robot.profiles[-1] == ("move_rel", "SLOW")
