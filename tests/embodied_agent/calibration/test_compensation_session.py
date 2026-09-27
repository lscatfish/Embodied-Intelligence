# SPDX-License-Identifier: Apache-2.0
"""放置自动补偿校正会话测试（issue #265）：fake robot/vision/motion/backend 注入。"""

from __future__ import annotations

import asyncio
import math
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（tests/vision 与 tests/agent 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
# agent 目录入 sys.path（step_testkit 符号，会话 fake 家族收敛处 #682）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from camera_model_testkit import publish_synthetic_model  # noqa: E402
from compensation_testkit import (  # noqa: E402
    _camera_store,
    _make_service,
    _start_kwargs,
    _wire,
)
from step_testkit import (  # noqa: E402
    BLOCK_ANGLE,
    CAPTURE,
    EXEC_ROTATION_DEG,
    HOME,
    TRAY_ANGLE,
    TRAY_XY,
    FakeCompensationMotion,
    FakeCompensationMotionManager,
    FakeCompensationRobot,
    FakeCompensationVision,
    world_heading_deg,
)

from embodied_agent.calibration.board.pose import (  # noqa: E402
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)
from embodied_agent.calibration.compensation.core import SharedYawEstimator  # noqa: E402
from embodied_agent.calibration.compensation.models import CompensationSample  # noqa: E402
from embodied_agent.calibration.compensation.report import build_session_view  # noqa: E402
from embodied_agent.calibration.compensation.session import (  # noqa: E402
    CompensationSession,
    CompensationSessionError,
    CompensationStage,
    PlacementCompensationService,
    observe_board_in_session,
)
from embodied_agent.calibration.compensation.store import ExperienceState, PlacementCompensationStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.robot.motion_hub import MotionControlHub  # noqa: E402
from robot_protocol.compensation_math import ToolPushCorrection  # noqa: E402
from robot_protocol.placement_math import wrap_yaw_deviation_deg  # noqa: E402
from robot_protocol.pose import (  # noqa: E402
    RobotPose,
    quaternion_angle_deg,
    quaternion_multiply,
    rpy_to_quaternion,
)
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402


@pytest.fixture
def harness(tmp_path, config):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"fake-image")
    motion = FakeCompensationMotion()
    store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
    robot = FakeCompensationRobot()
    vision = FakeCompensationVision(image_path=image, motion=motion)
    camera_store = _camera_store(tmp_path)
    service = _wire(
        PlacementCompensationService(
            robot=robot,
            camera_model_store=camera_store,
            store=store,
            config=config,
            motion=FakeCompensationMotionManager(motion),
            is_task_busy=lambda: False,
            vision=vision,
        ),
        robot=robot,
        vision=vision,
    )
    return SimpleNamespace(
        service=service, motion=motion, store=store, robot=robot, vision=vision, camera_store=camera_store
    )


class TestSequenceMinusBoardBaselineStep:
    """「删除步骤」式抽检（规范 §8 锚点 2，issue #781）：删除 BoardBaselineStep 后
    其余步骤零改动照常执行——start 直接进首轮，样本照常采集、报告照常落盘、
    板跟随退化为逐槽首测建档（ADR 0013 前的真实缺省回退路径：无开局全板观测，
    锚点/守卫基准随逐块放置累积，tray_references 由各槽首测现写）。"""

    @pytest.mark.asyncio
    async def test_sequence_minus_board_baseline_runs_unchanged(self, tmp_path, config, monkeypatch):
        from embodied_agent.calibration.compensation import session as cs

        monkeypatch.setattr(cs, "COMPENSATION_SEQUENCE", (cs.RoundStep,))
        logs: list[tuple] = []
        harness = _make_service(tmp_path, config, logger=SimpleNamespace(log=lambda *args: logs.append(args)))
        view = await harness.service.start(**_start_kwargs())  # 2 轮全自动

        assert view["stage"] == CompensationStage.WAITING_RESET.value
        # 序列只剩两轮步（board_baseline 已删，删一步不改其余）
        assert [s["id"] for s in view["sequence"]] == ["round_1", "round_2"]
        # 无开局全板观测：基线步的「开局全板观测建档」审计日志不应出现（对照基线步
        # 会打该日志）——板跟随退化为逐槽首测建档的判别点
        assert not any(entry[1] == "compensation_board_anchor" for entry in logs)
        # tray_references 由各槽首测现写（逐槽建档缺省回退）
        assert set(harness.service.session.tray_references) == {"T_RED", "T_YELLOW"}
        # 样本照常采集
        assert view["sample_count"] == 2
        assert [s for s in harness.service.session.samples if s.status == "failed"] == []

        view = await harness.service.confirm_reset()
        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["sample_count"] == 4
        # 报告照常落盘
        session_dir = Path(view["session_dir"])
        assert (session_dir / "report.txt").exists()
        assert (session_dir / "samples.json").exists()


class TestLearnSession:
    @pytest.mark.asyncio
    async def test_round_one_learns_bias_and_waits_reset(self, harness):
        view = await harness.service.start(**_start_kwargs())

        assert view["stage"] == CompensationStage.WAITING_RESET.value
        assert view["sample_count"] == 2
        # 随机映射是双射且落盘进视图
        assert sorted(view["mapping"].values()) == ["RED", "YELLOW"]
        # 放置带 tray_key（B 层路由依据）
        assert {tray_key for _target, tray_key in harness.motion.places} == {"T_RED", "T_YELLOW"}
        # 轮内即学即用：块 1 把世界系 −X 2mm 反旋到朝向系；块 2 即复用同一个
        # 工具向量。yaw 单层共享（v6，ADR 0013）：块 1 全量学到 −1.9°，块 2 顶着
        # 已生效的 −1.9° 残差归零，共享估计保持 −1.9°。
        # （#1892：放置朝向随槽实测角，yaw_err = BLOCK_ANGLE + EXEC_ROTATION = 1.9°，
        #  托盘框角常量被指令朝向承载而消去）
        experience = view["experience"]
        assert experience["fingerprints_match"] is True
        assert math.hypot(
            experience["tool_push_mm"]["forward_mm"], experience["tool_push_mm"]["left_mm"]
        ) == pytest.approx(2.0, abs=0.1)
        assert experience["learned_yaw_deg"] == pytest.approx(-1.9, abs=1e-6)
        assert experience["yaw_sample_count"] == 2
        # 生产快照的 XY 唯一来自共享工具朝向系；yaw 为单层共享值。
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(-1.9, abs=1e-6)
        assert snapshot.board_yaw_deg == pytest.approx(0.0)
        assert snapshot.tool_push_correction.magnitude_m() == pytest.approx(0.002, abs=0.0001)

    @pytest.mark.asyncio
    async def test_sample_records_tray_angle_and_transport_rotation(self, harness):
        """样本落盘：框角（学习参考）+ 搬运旋转（诊断）双通道（issue #268）。"""
        await harness.service.start(**_start_kwargs(rounds=1))
        sample = next(s for s in harness.service.session.samples if s.status == "ok")
        assert sample.tray_angle_deg == pytest.approx(TRAY_ANGLE)
        # #1892：放置朝向随槽实测角，yaw_err = BLOCK_ANGLE + EXEC_ROTATION（托盘框角消去）
        assert sample.deviation.yaw_err_deg == pytest.approx(BLOCK_ANGLE + EXEC_ROTATION_DEG)
        # #1892：放置 yaw 随槽角后，搬运旋转含槽角带来的法兰转动（诊断量口径合法变化）
        assert sample.deviation.transport_rotation_deg == pytest.approx(EXEC_ROTATION_DEG + TRAY_ANGLE)

    @pytest.mark.asyncio
    async def test_pick_place_height_semantics_with_table_archive(self, tmp_path, config):
        """抓放高度全触摸链（issue #660/#661）：抓取 Z = 台面触摸 + 块高 − grip_press_m、
        放置 Z = 盘面触摸 + 块高；无存档（VM）沿用原 z 不动。"""
        vision = FakeCompensationVision(table_touch_z=0.041, block_height=0.03)
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs(rounds=1))

        # 台面存档 0.041、槽底存档（托盘检测 Z）0.06、块高 30mm、下压默认 4mm
        assert [t.z for t in harness.motion.picks] == [pytest.approx(0.041 + 0.03 - 0.004)] * 2
        assert [t.z for t, _key in harness.motion.places] == [pytest.approx(0.06 + 0.03)] * 2

    @pytest.mark.asyncio
    async def test_pick_place_height_kept_without_table_archive(self, harness):
        """VM 后端无台面存档：抓放 Z 直传检测值，旧语义不变（issue #636）。"""
        await harness.service.start(**_start_kwargs(rounds=1))

        assert [t.z for t in harness.motion.picks] == [pytest.approx(0.05)] * 2
        assert [t.z for t, _key in harness.motion.places] == [pytest.approx(0.06)] * 2

    @pytest.mark.asyncio
    async def test_learning_heading_uses_executed_not_commanded_pose(self, tmp_path, config):
        """ADR 0013 数据纪律：入账朝向取放置后实测法兰位姿；命令≠执行时可区分且全角度落盘。"""
        motion = FakeCompensationMotion()
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        robot = FakeCompensationRobot(tracking_yaw_offset_deg=1.5)
        vision = FakeCompensationVision(image_path=image, motion=motion)
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )

        await service.start(**_start_kwargs(rounds=1))

        for sample in (s for s in service.session.samples if s.status == "ok"):
            executed_pose = RobotPose(
                **{name: getattr(sample.executed.pose, name) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}
            )
            # 执行位姿 = 命令位姿叠加注入的跟踪差（世界系左乘 Rz(1.5°)）
            commanded_q = sample.commanded.pose.quaternion
            expected_q = quaternion_multiply(rpy_to_quaternion(0.0, 0.0, math.radians(1.5)), commanded_q)
            assert quaternion_angle_deg(executed_pose.quaternion, expected_q) == pytest.approx(0.0, abs=1e-9)
            # 入账朝向必须等于实测位姿的朝向，不是命令位姿的
            assert sample.tool_push_increment.heading_deg == pytest.approx(world_heading_deg(executed_pose), abs=1e-9)
            assert sample.yaw_chain.executed_place_yaw_deg != pytest.approx(
                sample.yaw_chain.commanded_place_yaw_deg, abs=1e-3
            )

    @pytest.mark.asyncio
    async def test_tool_push_generalizes_across_trays_positions_and_wrap90_headings(self, tmp_path, config):
        """同一工具倾斜偏差只随最终法兰朝向旋转，不随托盘键或世界位置改写。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeCompensationMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        physical_tool_bias = ToolPushCorrection(forward_m=0.002, left_m=0.001)
        vision = FakeCompensationVision(
            image_path=image,
            motion=motion,
            block_bias=(0.0, 0.0),
            tool_bias=physical_tool_bias,
            exec_rotation=-1.0,  # 零 yaw 残差（#1892 口径：BLOCK_ANGLE + exec ≡ 0），本测试聚焦推压朝向
        )
        robot = FakeCompensationRobot()
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )

        expected_tool_correction = ToolPushCorrection(forward_m=-0.002, left_m=-0.001)
        for index, board_rotation_deg in enumerate((0.0, 44.0, 46.0, 89.0)):
            if index > 0:
                current = service.refresh_state()
                store.save_state(replace(current, board_yaw_offset_deg=board_rotation_deg))
                service.refresh_state()
            tray_angle = TRAY_ANGLE + board_rotation_deg
            vision.board_rotation_deg = board_rotation_deg
            vision.angle_overrides = {"RED": [tray_angle], "YELLOW": [tray_angle]}

            view = await service.start(**_start_kwargs(rounds=1))
            assert view["stage"] == CompensationStage.COMPLETE.value
            assert {sample.tray_color for sample in service.session.samples} == {"RED", "YELLOW"}
            learned_samples = [s for s in service.session.samples if s.tool_push_increment is not None]
            # #1892：放置朝向 = 槽实测角（含板转角与框角常量），不再经板 yaw 通道
            expected_heading = world_heading_deg(CAPTURE) + wrap_yaw_deviation_deg(TRAY_ANGLE + board_rotation_deg)
            assert {round(sample.tool_push_increment.heading_deg, 9) for sample in learned_samples} == {
                round(expected_heading, 9)
            }
            if index == 0:
                assert service.session.samples[0].deviation.magnitude_mm == pytest.approx(
                    physical_tool_bias.magnitude_m() * 1000.0
                )
                residual_samples = service.session.samples[1:]
            else:
                residual_samples = service.session.samples
            assert all(sample.deviation.magnitude_mm < 1e-9 for sample in residual_samples)
            learned = service.refresh_state().tool_push_estimator.correction
            assert (learned.forward_m, learned.left_m) == pytest.approx(
                (expected_tool_correction.forward_m, expected_tool_correction.left_m), abs=1e-12
            )
            await service.dismiss()

    @pytest.mark.asyncio
    async def test_first_sample_yaw_gate_exempt_learns_genuine_bias(self, tmp_path, config):
        """首样本建基准豁免 10° 门（issue #662）：估计器空态时真实大残差全量入账建基准，
        后续样本随补偿收敛——真实误差台阶（工具变化/标定切换）不再死锁拒学。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeCompensationMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        robot = FakeCompensationRobot()
        vision = FakeCompensationVision(
            image_path=image, motion=motion, exec_rotation=12.0
        )  # 块框 yaw 13.0°（#1892 口径：BLOCK_ANGLE+exec）
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )
        view = await service.start(**_start_kwargs(rounds=1))
        samples = [s for s in service.session.samples if s.status == "ok"]
        assert [s.yaw_status for s in samples] == ["learned"] * len(samples)
        # 首样本全量建基准（−13.0°），第二笔残差随补偿归零、学习值收敛
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(-13.0, abs=0.2)

    @pytest.mark.asyncio
    async def test_yaw_gate_applies_after_baseline_established(self, tmp_path, config):
        """基准建立后 10° 门继续生效（issue #268 伪影防护不变）：轮间出现 12° 台阶，
        该轮 yaw 全拒学、XY 照学，学习值停在既有基准。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeCompensationMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        vision = FakeCompensationVision(image_path=image, motion=motion, exec_rotation=-0.5)
        robot = FakeCompensationRobot()
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )
        view = await service.start(**_start_kwargs())  # 轮 1 干净建基准（残差 ~0°）
        baseline_yaw = view["experience"]["learned_yaw_deg"]
        vision.exec_rotation = 12.0  # 轮间出现 12° 台阶（伪影或真实皆先拒）
        await service.confirm_reset()
        round2 = [s for s in service.session.samples if s.round == 2 and s.status == "ok"]
        assert [s.yaw_status for s in round2] == ["skipped_outlier"] * len(round2)
        assert all(s.accepted for s in round2)  # XY 照学
        assert service.refresh_state().estimator.yaw_deg == pytest.approx(baseline_yaw, abs=1e-9)

    @pytest.mark.asyncio
    async def test_confirm_reset_completes_and_writes_report(self, harness):
        await harness.service.start(**_start_kwargs())
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["sample_count"] == 4
        session_dir = Path(view["session_dir"])
        assert (session_dir / "report.txt").exists()
        assert (session_dir / "samples.json").exists()
        images = list(session_dir.glob("r*_*.jpg"))
        assert len(images) == 4

    @pytest.mark.asyncio
    async def test_marker_recovery_after_restart(self, harness, tmp_path, config):
        await harness.service.start(**_start_kwargs())
        robot = FakeCompensationRobot()
        restarted = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=harness.camera_store,
                store=harness.store,
                config=config,
                motion=FakeCompensationMotionManager(FakeCompensationMotion()),
                is_task_busy=lambda: False,
                vision=harness.vision,
            ),
            robot=robot,
            vision=harness.vision,
        )
        assert restarted.session_view()["stage"] == CompensationStage.RECOVERY_REQUIRED.value
        await restarted.resolve_recovery()
        assert restarted.session_view()["stage"] == CompensationStage.IDLE.value


class TestVerifySession:
    @pytest.mark.asyncio
    async def test_verify_mode_freezes_experience_and_reports_verdict(self, harness):
        view = await harness.service.start(**_start_kwargs(mode="verify", rounds=1))

        assert view["stage"] == CompensationStage.COMPLETE.value
        # 经验保持空（验证模式不学习）
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(0.0)
        assert view["experience"]["tool_push_mm"] == {"forward_mm": 0.0, "left_mm": 0.0}
        session_dir = Path(view["session_dir"])
        report = (session_dir / "report.txt").read_text(encoding="utf-8")
        # 2mm 偏置超验收线 → 未通过
        assert "验收判定: 未通过" in report

    @pytest.mark.asyncio
    async def test_verify_passes_within_limits(self, tmp_path, config):
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        motion = FakeCompensationMotion()
        robot = FakeCompensationRobot()
        vision = FakeCompensationVision(image_path=image, motion=motion, block_bias=(0.0002, 0.0), exec_rotation=0.1)
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )
        view = await service.start(**_start_kwargs(mode="verify", rounds=1))
        session_dir = Path(view["session_dir"])
        report = (session_dir / "report.txt").read_text(encoding="utf-8")
        assert "验收判定: 通过" in report


class TestFinalizeReportAtomicWrite:
    """report.txt 落盘必须经 atomic_io 原子写且在线程池执行（issue #1038）：

    - 原子性：_finalize 直写（truncate→写→close 无 fsync）断电窗口会留半截验收档案，
      必须复用 `atomic_io.write_text_atomic`（临时文件+fsync+原子替换）；
    - 线程归属：写盘为阻塞 I/O，不得在事件循环线程同步执行（同文件其余 8 处 I/O
      全部 asyncio.to_thread，本处是 calibration 域唯一漏网）。
    走公开接口（start/confirm_reset 全流程），经 session 模块级名字打点观测。
    """

    @pytest.mark.asyncio
    async def test_finalize_report_write_uses_atomic_io(self, tmp_path, config, monkeypatch):
        from embodied_agent.calibration.compensation import session as cs

        written = []
        original = cs.write_text_atomic

        def atomic_spy(path, content):
            written.append(path)
            original(path, content)

        monkeypatch.setattr(cs, "write_text_atomic", atomic_spy)
        harness = _make_service(tmp_path, config)
        view = await harness.service.start(**_start_kwargs())
        assert view["stage"] == CompensationStage.WAITING_RESET.value
        await harness.service.confirm_reset()

        # 末轮报告只落一次盘，且必须经 atomic_io 原子写（不能直写 report.txt）
        assert len(written) == 1
        assert written[0] == Path(view["session_dir"]) / "report.txt"
        assert (Path(view["session_dir"]) / "report.txt").exists()

    @pytest.mark.asyncio
    async def test_finalize_report_write_runs_off_event_loop(self, tmp_path, config, monkeypatch):
        import threading

        from embodied_agent.calibration.compensation import session as cs

        loop_thread = threading.get_ident()  # 测试协程运行在事件循环线程
        write_threads = []
        original = cs.write_text_atomic

        def atomic_spy(path, content):
            write_threads.append(threading.get_ident())
            original(path, content)

        monkeypatch.setattr(cs, "write_text_atomic", atomic_spy)
        harness = _make_service(tmp_path, config)
        await harness.service.start(**_start_kwargs())
        await harness.service.confirm_reset()

        # 写盘发生且不在事件循环线程（asyncio.to_thread 卸载到线程池）
        assert write_threads
        assert all(ident != loop_thread for ident in write_threads)


class TestFailureHandling:
    @pytest.mark.asyncio
    async def test_recheck_miss_records_failed_sample_and_continues(self, tmp_path, config):
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        motion = FakeCompensationMotion()
        robot = FakeCompensationRobot()
        vision = FakeCompensationVision(image_path=image, motion=motion, miss_colors={"RED"})
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )
        view = await service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["sample_count"] == 2  # RED 复检失败也计入样本（failed），YELLOW 正常
        samples = service.session.samples
        failed = next(sample for sample in samples if sample.block_color == "RED")
        assert failed.status == "failed"
        assert failed.fail_code == "recheck_missed"

    @pytest.mark.asyncio
    async def test_recheck_out_of_tolerance_records_failed_sample(self, tmp_path, config):
        """落点超容差（interface 注入）：样本显式失败，经验不污染。"""
        vision = FakeCompensationVision(force_failure="position_out_of_tolerance")
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service.session.samples if sample.status == "failed"]
        assert len(failed) == 2
        assert all(sample.fail_code == "recheck_missed" for sample in failed)
        assert "落点偏离" in failed[0].fail_reason

    @pytest.mark.asyncio
    async def test_recheck_evidence_missing_fails_sample(self, tmp_path, config):
        """证据缺失（issue #310）：测量成功但无证据帧 → 显式失败，不静默放行。"""
        vision = FakeCompensationVision(evidence_missing=True)
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service.session.samples if sample.status == "failed"]
        assert len(failed) == 2
        assert all(sample.fail_code == "recheck_evidence_missing" for sample in failed)

    @pytest.mark.asyncio
    async def test_precheck_rejects_vm_backend(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VISION_BACKEND", "vm")
        config = AppConfig(_env_file=None)
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeCompensationMotion()
        service = PlacementCompensationService(
            robot=FakeCompensationRobot(),
            camera_model_store=_camera_store(tmp_path),
            store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
            config=config,
            motion=FakeCompensationMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeCompensationVision(image_path=image, motion=motion),
        )
        with pytest.raises(CompensationSessionError, match="预检"):
            await service.start(**_start_kwargs())

    @pytest.mark.asyncio
    async def test_cancel_from_waiting_reset(self, harness):
        await harness.service.start(**_start_kwargs())
        view = await harness.service.cancel()
        assert view["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None

    @pytest.mark.asyncio
    async def test_start_baseline_failure_aborts_cleanly(self, tmp_path, config):
        """开局建档失败路径（评审偏离① 接受条件，issue #781）：BoardBaselineStep 基线
        全板观测抛错 → start 抛 CompensationSessionError(reason="round_failed") 且
        __cause__ 链保留原始错误；会话回 IDLE、marker 清除、hub 释放、motion 收尾
        （旧实现残留半启动会话：stage=RUNNING/motion 占用/marker 留存，本测试锁定
        新收尾路径）。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeCompensationMotion()
        vision = FakeCompensationVision(image_path=image, motion=motion)
        # 仅开局建档观测（首帧 detect_trays_multi）抛错，随后恢复——RoundStep 前的
        # 基线观测是 start 内第一帧检测，恰落在基线步
        original_detect = vision.detect_trays_multi

        async def fail_baseline(*args, **kwargs):
            vision.detect_trays_multi = original_detect
            raise OSError("vision link down")

        vision.detect_trays_multi = fail_baseline
        # hub 装配经 compensation_testkit._make_service(motion_hub=) 收敛（评审 P3）；
        # 本测试仍需自建 vision/motion（首帧检测注入 + motion 收尾断言），故显式传入
        harness = _make_service(tmp_path, config, motion=motion, vision=vision, motion_hub=MotionControlHub())

        with pytest.raises(CompensationSessionError) as exc_info:
            await harness.service.start(**_start_kwargs())

        assert exc_info.value.reason == "round_failed"
        assert isinstance(exc_info.value.__cause__, OSError)  # cause 链保留原始错误
        assert harness.service.session_view()["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None  # marker 已清除
        assert harness.hub.active is None  # hub 已释放
        assert HOME in harness.motion.moves  # abort 收尾 return_home 已执行（motion 释放路径）


class TestIoFailureNotStuck:
    """issue #1033：start 后半段与收尾链 I/O 失败必须走既有回滚/_abort 收尾——
    会话不卡死 RUNNING（hub 可释放、可重新开始、cancel 可退出）。"""

    @staticmethod
    def _hub_harness(tmp_path, config):
        """含 MotionControlHub 与 motion manager 引用的装配（收尾链测试共用；
        hub 装配经 compensation_testkit._make_service(motion_hub=) 收敛，评审 P3）。"""
        return _make_service(tmp_path, config, motion_hub=MotionControlHub())

    @pytest.mark.asyncio
    async def test_start_session_dir_failure_rolls_back_to_idle(self, tmp_path, config, monkeypatch):
        """出错点 B：会话目录建立失败（盘满/权限）→ 回滚到 IDLE 并释放 hub，
        可立即重新开始。"""
        harness = self._hub_harness(tmp_path, config)

        def disk_full():
            raise OSError("disk full")

        monkeypatch.setattr(harness.store, "new_session_dir", disk_full)
        with pytest.raises(OSError, match="disk full"):
            await harness.service.start(**_start_kwargs())

        assert harness.service.session_view()["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None
        assert harness.hub.active is None

        monkeypatch.undo()  # 恢复目录建立后可立即重新开始（状态机真正走出去）
        view = await harness.service.start(**_start_kwargs())
        assert view["stage"] == CompensationStage.WAITING_RESET.value

    @pytest.mark.asyncio
    async def test_start_motion_task_failure_rolls_back_to_idle(self, tmp_path, config, monkeypatch):
        """出错点 A：机器人任务建立失败（运动链路 I/O）→ 回滚到 IDLE 并释放 hub。"""
        harness = self._hub_harness(tmp_path, config)

        async def link_down():
            raise OSError("robot link down")

        monkeypatch.setattr(harness.manager, "start_task2", link_down)
        with pytest.raises(OSError, match="robot link down"):
            await harness.service.start(**_start_kwargs())

        assert harness.service.session_view()["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None
        assert harness.hub.active is None

    @pytest.mark.asyncio
    async def test_finalize_report_write_failure_aborts_to_idle(self, tmp_path, config, monkeypatch):
        """出错点 D：末轮 report.txt 写盘失败 → 经 _abort 收尾回 IDLE（cause 链保留
        原始错误），不卡 RUNNING。

        report.txt 走 `atomic_io.write_text_atomic`（issue #1038）后，注入点在 session
        模块级名字打点；samples.json（store.write_json）不受该 patch 影响，无需一次性恢复。
        """
        from embodied_agent.calibration.compensation import session as cs

        harness = self._hub_harness(tmp_path, config)

        def disk_full(_path, _content):
            raise OSError("disk full")

        monkeypatch.setattr(cs, "write_text_atomic", disk_full)
        with pytest.raises(CompensationSessionError) as exc_info:
            await harness.service.start(**_start_kwargs(rounds=1))

        assert isinstance(exc_info.value.__cause__, OSError)
        assert harness.service.session_view()["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None
        assert harness.hub.active is None

    @pytest.mark.asyncio
    async def test_confirm_reset_marker_failure_stays_waiting_reset(self, tmp_path, config, monkeypatch):
        """出错点 G：轮间确认 marker 写盘失败 → 回滚保持 WAITING_RESET（可重试），
        不残留无驱动的 RUNNING。"""
        harness = self._hub_harness(tmp_path, config)
        await harness.service.start(**_start_kwargs())  # 首轮完成 → WAITING_RESET

        def disk_full(_payload):
            raise OSError("disk full")

        monkeypatch.setattr(harness.store, "save_session_marker", disk_full)
        with pytest.raises(OSError, match="disk full"):
            await harness.service.confirm_reset()

        assert harness.service.session_view()["stage"] == CompensationStage.WAITING_RESET.value

        monkeypatch.undo()  # 确认可重试（会话数据完好，第二轮正常收尾）
        view = await harness.service.confirm_reset()
        assert view["stage"] == CompensationStage.COMPLETE.value

    @pytest.mark.asyncio
    async def test_cancel_exits_orphaned_running_session(self, tmp_path, config, monkeypatch):
        """泄漏态出口：驱动协程被外部取消（CancelledError 绕过 _abort）把会话留在
        RUNNING 时，cancel 必须能收尾退出并释放 hub。"""
        harness = self._hub_harness(tmp_path, config)
        original_detect = harness.vision.detect_trays_multi

        async def slow_detect(*args, **kwargs):
            await asyncio.sleep(0.2)
            return await original_detect(*args, **kwargs)

        monkeypatch.setattr(harness.vision, "detect_trays_multi", slow_detect)
        task = asyncio.create_task(harness.service.start(**_start_kwargs()))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 1.0
        while not harness.motion.moves and loop.time() < deadline:
            await asyncio.sleep(0.005)  # 已进入开局建档观测（detect 挂起中）
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert harness.service.session_view()["stage"] == CompensationStage.RUNNING.value  # 已泄漏

        view = await harness.service.cancel()
        assert view["stage"] == CompensationStage.IDLE.value
        assert harness.hub.active is None
        assert harness.store.load_session_marker() is None

    @pytest.mark.asyncio
    async def test_teardown_persist_failure_still_exits(self, tmp_path, config, monkeypatch):
        """fix ④ 回归（评审 P2，变异 5 未锁）：teardown 内样本落盘失败（真实盘满最可能
        命中路径：轮末落盘先炸 → _abort → teardown 同盘再炸）——「状态机出口先行、
        marker 清除随后、样本落盘最后」的重排保证落盘失败仍回 IDLE + 释放 hub +
        清除 marker，且异常确实上抛（锁「不吞错」）；旧序 persist 先行会把会话留在
        WAITING_RESET/RUNNING 无出口。"""
        harness = self._hub_harness(tmp_path, config)
        await harness.service.start(**_start_kwargs())  # 首轮完成 → WAITING_RESET（marker 已写、hub 占用）

        def disk_full(_session_dir, _payload):
            raise OSError("disk full")

        monkeypatch.setattr(harness.store, "save_session_payload", disk_full)
        with pytest.raises(OSError, match="disk full"):  # 异常确实上抛（不吞）
            await harness.service.cancel()  # WAITING_RESET 取消 → _cancel_cleanup → _teardown

        # 状态机出口与 marker 清除先于落盘完成：落盘失败不残留任何会话占用
        assert harness.service.session_view()["stage"] == CompensationStage.IDLE.value
        assert harness.hub.active is None  # hub 已释放
        assert harness.store.load_session_marker() is None  # marker 已清除


class TestPersistFailureKeepsOldExperience:
    """issue #308 验收：学习落盘失败时已发布补偿快照不变。"""

    @pytest.mark.asyncio
    async def test_learn_save_failure_keeps_provider_on_old_experience(self, harness, monkeypatch):
        await harness.service.start(**_start_kwargs(rounds=1))  # 正常学一轮，经验已落盘发布
        await harness.service.dismiss()
        before = harness.service.correction_snapshot("T_RED")
        assert before.tool_push_correction.magnitude_m() > 0.0

        def boom(_state):
            raise OSError("disk full")

        monkeypatch.setattr(harness.store, "save_state", boom)
        with pytest.raises(CompensationSessionError):
            await harness.service.start(**_start_kwargs(rounds=1))  # 下轮首次入账即写盘失败

        assert harness.service.correction_snapshot("T_RED") == before


class TestProviderFingerprints:
    @pytest.mark.asyncio
    async def test_fingerprint_change_disables_compensation(self, harness):
        await harness.service.start(**_start_kwargs(rounds=1))  # 1 轮直接完成
        # 模拟标定变更（#590 全局模型单指纹）：重发布合成模型 → 新 revision_id → 新指纹
        publish_synthetic_model(harness.camera_store)
        harness.service.refresh_state()
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(0.0)
        assert snapshot.board_yaw_deg == pytest.approx(0.0)
        assert snapshot.tool_push_correction == ToolPushCorrection()

    @pytest.mark.asyncio
    async def test_layer_toggle(self, harness):
        await harness.service.start(**_start_kwargs(rounds=1))
        await harness.service.set_layers(yaw_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(0.0)
        assert snapshot.tool_push_correction.magnitude_m() == pytest.approx(0.002, abs=0.0001)
        await harness.service.set_layers(yaw_active=True, xy_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(-1.9)
        assert snapshot.tool_push_correction == ToolPushCorrection()


class TestBoardFollowProvider:
    """板位姿跟随的安全 yaw 经完整快照注入放置合成（issue #273，ADR 0011）。"""

    @staticmethod
    def _bind(harness, *, yaw_offset_deg: float, **flags):
        fingerprints = harness.service.layer_fingerprints()
        state = ExperienceState(
            fingerprints, True, True, SharedYawEstimator(), board_yaw_offset_deg=yaw_offset_deg
        ).with_activation(**flags)
        harness.store.save_state(state)
        harness.service.refresh_state()

    def test_yaw_offset_carried_by_board_channel(self, harness):
        self._bind(harness, yaw_offset_deg=10.0)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.board_yaw_deg == pytest.approx(10.0)
        # 学习 yaw 通道不携带板 yaw 偏移（偏移是整板位姿事实，不重复施加）
        assert snapshot.learned_yaw_deg == pytest.approx(0.0)

    def test_yaw_offset_masked_by_yaw_channel_valve(self, harness):
        """yaw 通道安全阀（issue #272）同时关闭板 yaw 跟随。"""
        self._bind(harness, yaw_offset_deg=10.0, yaw_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.board_yaw_deg == pytest.approx(0.0)

    def test_yaw_offset_independent_of_xy_channel_toggle(self, harness):
        """板 yaw 偏移是板位姿事实而非 XY 经验：关闭 XY 通道不关闭跟随。"""
        self._bind(harness, yaw_offset_deg=10.0, xy_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.board_yaw_deg == pytest.approx(10.0)

    def test_yaw_offset_wraps_into_safe_band(self, harness):
        """板转 80°：放置 yaw 施加 wrap90 折叠后的 -10°，法兰转角恒在 ±45° 内。"""
        self._bind(harness, yaw_offset_deg=80.0)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.board_yaw_deg == pytest.approx(-10.0)


class TestSessionBoardFollow:
    """会话内自动板跟随（ADR 0013）：守卫触发 → 全板观测几何裁决 → 可信续学，矛盾才停。"""

    @staticmethod
    def _three_color_kwargs(**overrides):
        return _start_kwargs(
            rounds=2, block_colors=["RED", "YELLOW", "BLUE"], tray_colors=["RED", "YELLOW", "BLUE"], **overrides
        )

    @pytest.mark.asyncio
    async def test_position_anomaly_triggers_follow_and_continues(self, tmp_path, config):
        """轮间整板平移 50mm：位置守卫触发 → 全板观测一致 → 跟随成功续跑；
        轮间板移动先完成刚体跟随，所有后续块均可学习。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：三槽锚点建档
        vision.board_offset = (0.05, 0.03)
        view = await harness.service.confirm_reset()  # 轮 2：守卫触发 → 自动跟随续学

        assert view["stage"] == CompensationStage.COMPLETE.value
        assert [s for s in harness.service.session.samples if s.status == "failed"] == []
        round2 = [s for s in harness.service.session.samples if s.round == 2]
        assert all(s.accepted is True for s in round2)
        # 补偿经验的板位姿事实已更新：锚点平移到新位置，累计转角不变
        state = harness.service.refresh_state()
        assert state.board_anchor is not None
        assert state.board_anchor["T_RED"].x_m == pytest.approx(TRAY_XY["RED"][0] + 0.05, abs=0.005)
        assert state.board_anchor["T_RED"].y_m == pytest.approx(TRAY_XY["RED"][1] + 0.03, abs=0.005)
        assert state.board_yaw_offset_deg == pytest.approx(0.0, abs=0.01)

    @pytest.mark.asyncio
    async def test_bootstrap_enables_follow_from_first_block(self, tmp_path, config):
        """开局全板建档（ADR 0013）：第一轮第一块前板被移动，锚点已足够，立即跟随续学。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        service = harness.service
        original_find = vision.find_tray_detailed

        async def move_board_after_bootstrap(*args, **kwargs):
            vision.board_offset = (0.05, 0.03)  # 建档完成后、首轮第一块检测时板被移动
            vision.find_tray_detailed = original_find
            return await original_find(*args, **kwargs)

        vision.find_tray_detailed = move_board_after_bootstrap
        view = await service.start(**self._three_color_kwargs())

        # 开局建档：三槽锚点与守卫基准在 start 内就位
        assert view["stage"] == CompensationStage.WAITING_RESET.value
        assert [s for s in service.session.samples if s.status == "failed"] == []
        state = service.refresh_state()
        assert state.board_anchor is not None
        assert state.board_anchor["T_RED"].x_m == pytest.approx(TRAY_XY["RED"][0] + 0.05, abs=0.005)

    @pytest.mark.asyncio
    async def test_unreconstructable_board_fails_sample(self, tmp_path, config):
        """全板观测零特征（目标区全盲）→ 跟随裁决失败 → 样本显式失败（宁可停不猜）。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        vision.board_offset = (0.05, 0.03)
        vision.not_found = True
        await harness.service.confirm_reset()

        failed = [s for s in harness.service.session.samples if s.round == 2 and s.status == "failed"]
        assert len(failed) == 3
        assert all(s.fail_code == "tray_not_found" for s in failed)

    @pytest.mark.asyncio
    async def test_ambiguity_adjudicated_by_board_geometry_after_follow(self, tmp_path, config):
        """同色多候选（真槽 + 远处游离块）：锚点足够时跟随裁决出落在基准容差内的真槽。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1 干净建档
        vision.extra_candidates = {"RED": [(0.90, 0.90, TRAY_ANGLE)]}  # 轮 2 红槽出现游离候选
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        assert [s for s in harness.service.session.samples if s.round == 2 and s.status == "failed"] == []

    @pytest.mark.asyncio
    async def test_session_observation_uses_placed_block_centers(self, tmp_path, config):
        """会话全板观测：本轮已放块以仅中心（frame_angle=None）顶替其缺测槽位。"""
        vision = FakeCompensationVision(block_positions={"RED": (0.60, 0.10)})
        harness = _make_service(tmp_path, config, vision=vision)
        # 白盒解锁（issue #781）：直接构造 CompensationSession 值对象 + 调模块级公开
        # 函数，不再直写服务私有会话 / 直调私有方法
        session = CompensationSession(
            block_colors=("RED",),
            tray_colors=("GREEN",),
            session_placed_map={"RED": "T_GREEN"},  # 红块坐绿槽（GREEN 不在 fake 槽位表 → 槽缺测）
            anchor_slots={"T_GREEN": SlotObservation(x_m=0.60, y_m=0.10, frame_angle_deg=TRAY_ANGLE)},
        )

        observed = await observe_board_in_session(session=session, robot=harness.robot, vision=harness.vision)

        assert observed["T_GREEN"].frame_angle_deg is None  # 仅中心：块角度不进观测
        assert (observed["T_GREEN"].x_m, observed["T_GREEN"].y_m) == pytest.approx((0.60, 0.10))

    def test_placed_marker_keeps_actual_recheck_center(self):
        """已放块标记保存复检实际中心，不回退到理论槽中心，也不伪造框角。"""
        session = CompensationSession()
        session.record_placement("RED", "T_GREEN", (0.50, 0.20))
        session.record_placed_marker("RED", "T_GREEN", (0.501, 0.198))

        assert session.anchor_slots["T_GREEN"] == SlotObservation(x_m=0.501, y_m=0.198, frame_angle_deg=None)
        assert session.session_placed == [(0.501, 0.198)]

    def test_placed_marker_preserves_anchored_frame_angle(self):
        """已放块标记顶替锚点槽位时保留该槽既有框角。

        回归（2026-09-26 实机事故，数值分析 §6.1）：学习轮 6 块放完 = 6 槽锚点
        全无框角落盘，下一局开局对齐无任何双侧框角对 → 锁平移先验 → 63.56°
        真扭转残差 36~113mm 级联拒绝 → 经验作废。位置取块中心不变，只救框角。
        """
        session = CompensationSession(
            anchor_slots={"T_GREEN": SlotObservation(x_m=0.50, y_m=0.20, frame_angle_deg=TRAY_ANGLE)}
        )
        session.record_placed_marker("RED", "T_GREEN", (0.501, 0.198))

        assert session.anchor_slots["T_GREEN"] == SlotObservation(x_m=0.501, y_m=0.198, frame_angle_deg=TRAY_ANGLE)

    def test_marker_replaced_anchor_follows_large_twist(self):
        """整轮放置标记顶替后的六槽锚点仍能跟随大角度扭转（端到端数学锁）。

        复现 2026-09-26 实机：学习锚点经 6 次 record_placed_marker 顶替、
        用户扭转板 +63.56°（实测全相似解 RMS 0.47mm）后开局对齐应成功跟随，
        而不是锁平移诚实拒绝、经验作废。
        """
        twist_deg = 63.56
        center = (0.52, 0.18)
        grid = [
            ("T_RED", (-0.0385, -0.085), ("RED", "T_RED")),
            ("T_ORANGE", (-0.0385, 0.0), ("ORANGE", "T_ORANGE")),
            ("T_YELLOW", (-0.0385, 0.085), ("YELLOW", "T_YELLOW")),
            ("T_GREEN", (0.0385, 0.0), ("GREEN", "T_GREEN")),
            ("T_BLUE", (0.0385, -0.085), ("BLUE", "T_BLUE")),
            ("T_PURPLE", (0.0385, 0.085), ("PURPLE", "T_PURPLE")),
        ]
        theta = math.radians(twist_deg)
        anchor: dict[str, SlotObservation] = {
            key: SlotObservation(x_m=center[0] + off[0], y_m=center[1] + off[1], frame_angle_deg=TRAY_ANGLE)
            for key, off, _ in grid
        }
        session = CompensationSession(anchor_slots=anchor)
        for key, off, (block_color, tray_key) in grid:
            # 标记中心带 ~0.8mm 放置偏置（实机 21/21 对 +x 系统偏差量级）
            session.record_placed_marker(block_color, tray_key, (center[0] + off[0] + 0.0008, center[1] + off[1]))
        observed: dict[str, SlotObservation] = {}
        for key, off, _ in grid:
            rx = off[0] * math.cos(theta) - off[1] * math.sin(theta)
            ry = off[0] * math.sin(theta) + off[1] * math.cos(theta)
            observed[key] = SlotObservation(
                x_m=center[0] + rx,
                y_m=center[1] + ry,
                frame_angle_deg=(((TRAY_ANGLE + twist_deg) + 45.0) % 90.0) - 45.0,  # mod 90 折叠规范角
            )

        transform = estimate_board_transform(observed=observed, anchor=session.anchor_slots)

        assert transform is not None, "标记顶替后的锚点必须仍能跟随真扭转（锁平移误拒）"
        assert transform.rotation_deg == pytest.approx(twist_deg, abs=0.2)
        assert transform.rms_residual_m < 0.002

    @pytest.mark.asyncio
    async def test_board_rotation_before_block_is_learnable(self, tmp_path, config):
        """闸①②：轮间整板旋转 10° 后，先重建基准，当前轮样本正常学习。

        回归：2026-08-19 现场会话中板动后的污染残差曾照常入账，alpha 积分累积到 6.3mm。
        """
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：干净学习
        vision.board_rotation_deg = 10.0  # 轮间整板旋转（槽位移 >15mm，位置守卫触发）
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service.session.samples if s.round == 2]
        assert all(s.status == "ok" for s in round2)
        # 轮间板移动已在抓放前完成重建，当前轮全部样本可学习。
        assert all(s.accepted is True for s in round2)
        # 无污染：工具推压仍在轮 1 收敛水平（2mm 物理偏置），不被几何残差拽走
        state = harness.service.refresh_state()
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.002, abs=0.001)

    @pytest.mark.asyncio
    async def test_frame_jump_follow_rebaselines_before_block(self, tmp_path, config):
        """框角变化在抓放前被发现时，先重建基准再继续本块。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        vision.board_rotation_deg = 3.0  # 槽位移 ~9mm < 15mm 位置容差，但框角跳 3° > 1.5° 守卫
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service.session.samples if s.round == 2]
        assert all(s.status == "ok" for s in round2)
        assert all(s.accepted is True for s in round2)

    @pytest.mark.asyncio
    async def test_large_board_rotation_current_block_uses_fresh_observation(self, tmp_path, config):
        """issue #656 回归：轮间整板旋转 70°（现场实锤场景）——跟随成功后当前块
        必须用新鲜重测的槽位（XY + 框角），不被经验 anchor 的旧板位传播值覆盖；
        落槽前 yaw 守卫：重测框角 −19.5° 被板 yaw 通道（70° wrap90 = −20°）覆盖 → 落槽；
        该块闸①整体拒学，后续块恢复。

        旧行为：anchor 被旧观测覆盖 + 放置 yaw 零修正 → 当前块按错位基准硬放
        （现场落点偏 ~18°，复检块角与框角差 40°，yaw 学习全跳）。
        """
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：干净建档
        vision.board_rotation_deg = 70.0  # 轮间大角度转板（位置守卫必然触发）
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service.session.samples if s.round == 2]
        # 跟随成功后续学：无 place_yaw_mismatch 失败（板 yaw 通道接管框角）
        assert all(s.status == "ok" for s in round2), [s.fail_code for s in round2]
        # 当前块（轮 2 首块）落点 = 旋转后的真实目标槽位（旧行为曾按旧板位硬放）
        round2_places = harness.motion.places[3:]  # 轮1 三块之后
        first_target_tray = round2[0].tray_color
        expected_xy = vision.board_point(*TRAY_XY[first_target_tray])
        assert (round2_places[0][0].x, round2_places[0][0].y) == pytest.approx(expected_xy, abs=1e-9)
        assert round2[0].tray_angle_deg == pytest.approx(TRAY_ANGLE + 70.0, abs=1e-6)
        # 轮间板移动已在抓放前完成重建，当前轮全部样本可学习。
        assert all(s.accepted is True for s in round2)

    @pytest.mark.asyncio
    async def test_place_yaw_guard_fails_when_board_yaw_uncovered(self, tmp_path, config):
        """落槽前 yaw 守卫（issue #656）：跟随已尝试但板 yaw 通道仍覆盖不了重测框角时
        显式失败不硬放——90° 折叠 + 正方形双解下不猜修正量（只拒不猜）。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        # 轮 2：板不动但槽位整体偏移 50mm（位置守卫触发跟随尝试）；观测帧帧多报框角 +20°
        # （find/multi 同口径——跟随的框角交叉验证亦见 +20° → 判几何矛盾，跟随失败，
        # 板 yaw 通道仍 0°，覆盖不了 +20° 重测框角）→ 显式失败（旧行为：按错位 yaw 硬放）
        vision.board_offset = (0.05, 0.03)
        vision.angle_overrides = {color: [TRAY_ANGLE + 20.0] for color in ("RED", "YELLOW", "BLUE")}
        await harness.service.confirm_reset()

        round2 = [s for s in harness.service.session.samples if s.round == 2]
        assert round2[0].status == "failed"
        assert round2[0].fail_code == "frame_angle_jump"
        # 失败的块没有发生放置（硬放被拦下）：只保留轮1的三次放置
        assert len(harness.motion.places) == 3

    @pytest.mark.asyncio
    async def test_genuine_large_bias_regime_shift_learns_fast(self, tmp_path, config):
        """闸③ 不挡真误差（issue #547）：6mm 真实物理偏置——前两条超软门拒收，
        第三条同向即范式迁移全量追上，第四条回到正常积分；最终修正 ≈6mm。"""
        vision = FakeCompensationVision(block_bias=(0.006, 0.0))
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：两条均超 3mm 软门 → 拒收
        view = await harness.service.confirm_reset()  # 轮 2：第三条触发迁移，第四条正常

        assert view["stage"] == CompensationStage.COMPLETE.value
        samples = [s for s in harness.service.session.samples if s.status == "ok"]
        assert [s.accepted for s in samples] == [False, False, True, True]
        state = harness.service.refresh_state()
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.006, abs=0.001)


# ─── issue #272：会话严格守卫 / 完成态 / 通道启停 / 闭环收敛 ───


class TestTrayStationSearch:
    """主位失检换站位重试（2026-09-27 学习跳两块事故）：子站位与主位同等重要。"""

    @pytest.mark.asyncio
    async def test_main_station_miss_recovers_at_sub_station(self, tmp_path, config):
        """主位检不到托盘（档案窗口失检场景）→ 换子站位检出 → 正常学习，不再跳块。

        2026-09-27 实机：红/橙槽主位拍照档案检出为空（可见候选全是已放块被
        正确排除），学习会话直接判 tray_not_found 跳块——子站位从未被尝试。
        """
        vision = FakeCompensationVision()
        original_find = vision.find_tray_detailed
        motion_holder: dict = {}

        async def find_miss_until_station_goto(color, capture_pose, **kwargs):
            if not motion_holder["motion"].station_moves:
                return SimpleNamespace(selected=None, candidates=[], selection_reason="not_found")
            return await original_find(color, capture_pose, **kwargs)

        vision.find_tray_detailed = find_miss_until_station_goto
        harness = _make_service(
            tmp_path,
            config,
            vision=vision,
            tray_search_stations=lambda: [TARGET_AREA_OBS, "target_sub_1"],
        )
        motion_holder["motion"] = harness.motion

        view = await harness.service.start(**_start_kwargs())

        assert "target_sub_1" in harness.motion.station_moves  # 换位重试确实发生
        failed = [s for s in harness.service.session.samples if s.status == "failed"]
        assert failed == []  # 不再因主位失检跳块
        assert view["stage"] == CompensationStage.WAITING_RESET.value

    @pytest.mark.asyncio
    async def test_all_stations_miss_still_fails_honestly(self, tmp_path, config):
        """全部站位失检：诚实 tray_not_found（换位重试不是兜底，物理没有就报没有）。"""
        vision = FakeCompensationVision()
        vision.not_found = True
        harness = _make_service(
            tmp_path,
            config,
            vision=vision,
            tray_search_stations=lambda: [TARGET_AREA_OBS, "target_sub_1"],
        )

        await harness.service.start(**_start_kwargs())

        assert "target_sub_1" in harness.motion.station_moves
        failed = [s for s in harness.service.session.samples if s.status == "failed"]
        assert failed and all(s.fail_code == "tray_not_found" for s in failed)


class TestBoardFollowAuditLog:
    """板位姿跟随审计日志（issue #273）：锚点建档与跟随事件全程留痕。"""

    @pytest.mark.asyncio
    async def test_follow_and_anchor_write_audit_log(self, tmp_path, config):
        logs = []
        logger = SimpleNamespace(log=lambda *args: logs.append(args))
        harness = _make_service(tmp_path, config, logger=logger)
        anchor = {
            "T_RED": SlotObservation(x_m=0.40, y_m=-0.10, frame_angle_deg=5.0),
            "T_GREEN": SlotObservation(x_m=0.485, y_m=-0.10, frame_angle_deg=5.0),
            "T_BLUE": SlotObservation(x_m=0.57, y_m=-0.10, frame_angle_deg=5.0),
        }

        await harness.service.set_board_anchor(anchor, reason="开局建图自举（板未动默认假设）")
        transform = BoardTransform(dx_m=0.01, dy_m=0.0, rotation_deg=10.0, inlier_count=6, rms_residual_m=0.001)
        await harness.service.apply_board_follow(transform, anchor)

        actions = [entry[1] for entry in logs]
        assert "compensation_board_anchor" in actions
        assert "compensation_board_follow" in actions
        follow_message = next(entry[2] for entry in logs if entry[1] == "compensation_board_follow")
        assert "+10.00" in follow_message  # 旧 → 新 yaw 偏移
        assert "RMS" in follow_message  # 估计质量
        # 持久化：锚点与累计偏移落盘
        state = harness.service.refresh_state()
        assert state.board_anchor is not None
        assert state.board_yaw_offset_deg == pytest.approx(10.0)


class TestSessionGuards:
    """会话严格守卫（issue #272）：人工在场场景宁可停绝不猜。"""

    @pytest.mark.asyncio
    async def test_session_placed_same_color_excluded_from_ambiguity(self, tmp_path, config):
        """回归（issue #291）：本会话放入槽位的同色块不参与歧义计数。

        双色错排必为 RED→YELLOW、YELLOW→RED：第 1 步红块入黄槽后，第 2 步搜 RED
        检出「红托盘 + 黄槽内红块」两候选。#285 注入共享 VisionService 后 _world=None，
        就近已放置排除失效，该步曾以 tray_ambiguous 失败（自动校正不全实锤路径）；
        恢复后红块按会话内排除集排除，样本照常学习。真异物（远离已放置位）仍歧义即失败，
        由 test_ambiguous_tray_candidates_fail_sample 守住。
        """
        vision = FakeCompensationVision(extra_candidates={"RED": [(*TRAY_XY["YELLOW"], TRAY_ANGLE)]})
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service.session.samples if sample.status == "failed"]
        assert failed == []
        red_sample = next(sample for sample in harness.service.session.samples if sample.tray_color == "RED")
        assert red_sample.status == "ok"

    @pytest.mark.asyncio
    async def test_session_placed_exclusion_resets_between_rounds(self, tmp_path, config):
        """排除集随轮清空（issue #291）：轮间人工摆回后场上无残留，上轮落点不得带入本轮。"""
        vision = FakeCompensationVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        assert harness.service.session.session_placed != []
        vision.not_found = True  # 本轮目标区全盲：轮 2 不会产生任何新放置
        await harness.service.confirm_reset()
        assert harness.service.session.session_placed == []

    @pytest.mark.asyncio
    async def test_ambiguous_tray_candidates_fail_sample(self, tmp_path, config):
        """同色多候选 → 歧义即失败（残留块/异物场景），该块不放、不污染经验。"""
        vision = FakeCompensationVision(extra_candidates={"RED": [(0.9, 0.9, 1.0)]})
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = next(sample for sample in harness.service.session.samples if sample.tray_color == "RED")
        assert failed.status == "failed"
        assert failed.fail_code == "tray_ambiguous"
        # 另一托盘不受影响，照常学习
        ok = next(sample for sample in harness.service.session.samples if sample.tray_color == "YELLOW")
        assert ok.status == "ok"

    @pytest.mark.asyncio
    async def test_tray_position_anomaly_fails_sample(self, tmp_path, config):
        """托盘候选位置偏离本会话首测建档超容差 → 显式失败（残留块误识别防线）。"""
        vision = FakeCompensationVision(position_overrides={"RED": [(0.40, 0.20), (0.90, 0.90)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：首测建档 (0.40, 0.20)
        view = await harness.service.confirm_reset()  # 轮 2：位置跳到 (0.90, 0.90)
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = next(
            sample for sample in harness.service.session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert failed.status == "failed"
        assert failed.fail_code == "tray_position_anomaly"
        assert "偏离本会话首测" in failed.fail_reason

    @pytest.mark.asyncio
    async def test_tray_position_within_tolerance_passes(self, tmp_path, config):
        """位置在容差内（毫米级检测噪声）不触发守卫。"""
        vision = FakeCompensationVision(position_overrides={"RED": [(0.40, 0.20), (0.405, 0.204)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        await harness.service.confirm_reset()
        sample = next(
            sample for sample in harness.service.session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert sample.status == "ok"

    @pytest.mark.asyncio
    async def test_frame_angle_guard_fails_without_board_evidence(self, tmp_path, config):
        """放置前框角跳变但全板没有对应证据时，当前块显式失败而不硬放。"""
        vision = FakeCompensationVision(angle_overrides={"RED": [TRAY_ANGLE, TRAY_ANGLE + 3.0]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：框角基准 0.5°，yaw 正常学
        await harness.service.confirm_reset()  # 轮 2：RED 框角跳到 3.5°（伪影）
        sample = next(
            sample for sample in harness.service.session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert sample.status == "failed"
        assert sample.fail_code == "frame_angle_jump"
        state = harness.service.refresh_state()
        assert state.estimator.yaw_deg == pytest.approx(-1.9, abs=1e-6)
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.002, abs=0.001)

    @pytest.mark.asyncio
    async def test_guard_bases_reset_between_sessions(self, tmp_path, config):
        """守卫基准是会话级的：新会话重新建档（托盘允许在会话间被人工移动）。"""
        vision = FakeCompensationVision(position_overrides={"RED": [(0.40, 0.20), (0.90, 0.90)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        await harness.service.confirm_reset()  # 轮 2 触发位置守卫失败
        await harness.service.dismiss()
        # 新会话（托盘回正常位置）：首测重新建档，不再报上个会话的位置差异
        harness2 = _make_service(tmp_path, config)
        await harness2.service.start(**_start_kwargs(rounds=1))
        sample = next(sample for sample in harness2.service.session.samples if sample.tray_color == "RED")
        assert sample.status == "ok"


class TestCompletionFlow:
    """完成态出口 + 页内报告 + 续学（issue #272）。"""

    @pytest.mark.asyncio
    async def test_zero_sample_round_exposed_and_warned(self, tmp_path, config):
        """整轮 0 有效样本（目标区托盘未就位场景）→ last_round 暴露 + 不静默（issue #277）。"""
        vision = FakeCompensationVision(not_found=True)
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs())
        assert view["stage"] == CompensationStage.WAITING_RESET.value
        assert view["last_round"] == {"round": 1, "total": 2, "accepted": 0}
        assert view["sample_count"] == 2  # 失败样本照常计入
        view = await harness.service.confirm_reset()
        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["last_round"]["accepted"] == 0

    @pytest.mark.asyncio
    async def test_normal_round_last_round_stats(self, harness):
        view = await harness.service.start(**_start_kwargs())
        assert view["last_round"] == {"round": 1, "total": 2, "accepted": 2}

    @pytest.mark.asyncio
    async def test_dismiss_returns_idle_and_keeps_report(self, harness):
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        report = view["report"]
        assert report["mode"] == "learn"
        assert len(report["samples"]) == 2
        assert report["samples"][0]["block_color"] in ("RED", "YELLOW")
        view = await harness.service.dismiss()
        assert view["stage"] == CompensationStage.IDLE.value
        assert view["report"] is not None  # dismiss 后报告留存页内展示

    @pytest.mark.asyncio
    async def test_dismiss_requires_complete_stage(self, harness):
        with pytest.raises(CompensationSessionError) as exc_info:
            await harness.service.dismiss()
        assert exc_info.value.reason == "not_complete"

    @pytest.mark.asyncio
    async def test_learn_continues_on_existing_experience(self, harness):
        """续学：dismiss 后开新会话，经验在既有基础上递推（不强制清空）。"""
        await harness.service.start(**_start_kwargs(rounds=1))
        await harness.service.dismiss()
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        # 共享工具向量不按托盘重复学习；第二个会话继续在同一估计上积分。
        tool_push = view["experience"]["tool_push_mm"]
        assert math.hypot(tool_push["forward_mm"], tool_push["left_mm"]) == pytest.approx(2.0, abs=0.1)
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(-1.9, abs=0.3)

    @pytest.mark.asyncio
    async def test_verify_verdict_history_accumulates(self, harness):
        await harness.service.start(**_start_kwargs(mode="verify", rounds=1))
        await harness.service.dismiss()
        view = await harness.service.start(**_start_kwargs(mode="verify", rounds=1))
        history = view["verdict_history"]
        assert len(history) == 2
        assert all(entry["verdict"]["passed"] is False for entry in history)  # 2mm 偏置超验收线
        assert history[0]["layers"] == {
            "xy_active": True,
            "yaw_active": True,
        }
        # 结构化报告带 verdict 与回归诊断字段
        assert view["report"]["verify_verdict"]["passed"] is False
        assert "regression" in view["report"]


class TestChannelToggles:
    """通道级启停（issue #272）：XY/yaw 独立开关；v6 起 yaw 为单层共享（ADR 0013）。"""

    @pytest.mark.asyncio
    async def test_channel_toggles_mask_provider(self, harness):
        await harness.service.start(**_start_kwargs(rounds=1))
        await harness.service.set_layers(yaw_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(0.0)
        assert snapshot.tool_push_correction.magnitude_m() == pytest.approx(0.002, abs=0.0001)
        await harness.service.set_layers(yaw_active=True, xy_active=False)
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(-1.9)
        assert snapshot.tool_push_correction == ToolPushCorrection()

    @pytest.mark.asyncio
    async def test_channel_flags_exposed_in_view(self, harness):
        view = await harness.service.start(**_start_kwargs(rounds=1))
        experience = view["experience"]
        assert experience["xy_active"] is True
        assert experience["yaw_active"] is True

    @pytest.mark.asyncio
    async def test_reset_experience_keeps_channel_toggles(self, harness):
        """清空经验不得重置启停开关（issue #281 服务层接线回归）。

        yaw 通道是安全阀：操作工在 yaw 异常时关掉它只保留 XY 补偿。旧实现
        reset_experience 未回传 flag，save_state 默认值 True 把关掉的安全阀
        静默打开。状态迁移语义本身由 CompensationExperience interface 测试覆盖，
        本用例只保留服务层接线的薄断言。
        """
        await harness.service.start(**_start_kwargs(rounds=1))
        await harness.service.set_layers(xy_active=False, yaw_active=False)

        state = await harness.service.reset_experience()

        # 启停原样保留（旧实现此处全部变 True）
        assert state.activation_flags() == {
            "xy_active": False,
            "yaw_active": False,
        }


# ─── 闭环收敛回归（issue #272 核心）：fake 物理一致（z 朝下 + 补偿真实施加） ───


class TestSessionViewPureFunction:
    """build_session_view 纯函数独立单测（issue #423）：不建服务/硬件即可组装页面视图。"""

    def test_assembles_contract_fields_from_plain_inputs(self):
        session = CompensationSession(
            stage=CompensationStage.WAITING_RESET,
            mode="learn",
            round_index=2,
            rounds_total=3,
            mapping={"RED": "YELLOW"},
            block_colors=("RED",),
            tray_colors=("YELLOW",),
            held=True,
            session_dir="runtime_config/calibration/sessions/2026",
            samples=[
                CompensationSample(
                    round=1,
                    block_color="RED",
                    tray_color="YELLOW",
                    tray_key="T_YELLOW",
                    mode="learn",
                    status="ok",
                    timestamp="2026-08-14T10:00:00",
                )
            ],
            last_round={"round": 1, "total": 1, "accepted": 1},
            last_verdict={"passed": True},
        )
        view = build_session_view(
            session,
            state=ExperienceState({"fp": "a"}, True, True, SharedYawEstimator()),
            fingerprints={"fp": "a"},
            report={"mode": "learn"},
            verdict_history=[{"verdict": {"passed": False}}],
        )
        assert view["stage"] == "waiting_reset"
        assert view["mode"] == "learn"
        assert view["round_index"] == 2
        assert view["rounds_total"] == 3
        assert view["mapping"] == {"RED": "YELLOW"}
        assert view["held"] is True
        assert view["session_dir"] == "runtime_config/calibration/sessions/2026"
        assert view["sample_count"] == 1
        assert view["last_round"] == {"round": 1, "total": 1, "accepted": 1}
        assert view["verify_verdict"] == {"passed": True}
        assert view["report"] == {"mode": "learn"}
        assert view["verdict_history"] == [{"verdict": {"passed": False}}]
        # ΔT_mean 调试展示字段已随手动六自由度机制退役（issue #594）
        assert "delta_t_mean" not in view
        assert view["experience"] == {
            "fingerprints_match": True,
            "xy_active": True,
            "yaw_active": True,
            "learned_yaw_deg": 0.0,
            "yaw_sample_count": 0,
            "tool_push_mm": {"forward_mm": 0.0, "left_mm": 0.0},
        }

    def test_empty_session_view_defaults(self):
        view = build_session_view(
            CompensationSession(),
            state=ExperienceState.empty(),
            fingerprints={},
            report=None,
            verdict_history=[],
        )
        assert view["sample_count"] == 0
        # 空指纹不绑定：失效链判定保持 False
        assert view["experience"]["fingerprints_match"] is False


class TestLearnClosedLoopConvergence:
    @pytest.mark.asyncio
    async def test_learn_converges_with_downward_place_pose(self, tmp_path, config):
        """学习闭环端到端收敛：首块残差 = 物理偏置（yaw -2°），逐轮几何收敛到 ~0。

        轮内即学即用 + 单层共享积分递推的真实动力学（v6，ADR 0013）：首样本全量
        建立基准，之后按 alpha=0.5 几何收敛（每访一次残差减半、无静差）。
        两个历史 bug 在本断言下都会显形：
        - 施加方向反转（旧法兰局部最右乘）：残差逐轮翻倍发散（2°→4°→8°…，2026-08-07
          上机实锤）；
        - 增量当绝对值 EMA（静差 bug）：稳态残差停在偏置一半（1°），永不收敛。
        """
        motion = FakeCompensationMotion()
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        # 物理偏置：XY (1.2, -0.8)mm；yaw = 1.0 + (-2.5) = -1.5°（#1892 口径：托盘角消去）
        vision = FakeCompensationVision(
            image_path=image, motion=motion, block_bias=(0.0012, -0.0008), exec_rotation=-2.5
        )
        robot = FakeCompensationRobot()
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
                config=config,
                motion=FakeCompensationMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            ),
            robot=robot,
            vision=vision,
        )

        await service.start(**_start_kwargs(rounds=6))
        for _ in range(5):
            view = await service.confirm_reset()
        assert view["stage"] == CompensationStage.COMPLETE.value

        # 轮 1 首块（零经验）：残差 = 物理偏置本身
        first = next(s for s in service.session.samples if s.status == "ok")
        assert first.deviation.yaw_err_deg == pytest.approx(-1.5, abs=1e-6)
        assert first.deviation.magnitude_mm == pytest.approx(math.hypot(1.2, -0.8), abs=1e-6)

        # 逐轮最大残差有界（方向反转 bug 此处逐轮翻倍：2→4→8）
        for round_index in range(1, 7):
            samples = [s for s in service.session.samples if s.round == round_index and s.status == "ok"]
            assert max(abs(s.deviation.yaw_err_deg) for s in samples) <= 2.0 + 1e-6
        # 末轮收敛（静差 bug 此处停在 1°）
        final = [s for s in service.session.samples if s.round == 6 and s.status == "ok"]
        assert len(final) == 2
        for sample in final:
            assert abs(sample.deviation.yaw_err_deg) < 0.5
            assert sample.deviation.magnitude_mm < 0.5
        # 经验收敛到物理偏置的负值（应施加的修正量）
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(1.5, abs=0.3)
