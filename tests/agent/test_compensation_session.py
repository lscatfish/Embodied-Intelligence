"""放置自动补偿校正会话测试（issue #265）：fake robot/vision/motion/backend 注入。"""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from embodied_agent.calibration.compensation import CompensationDeviation
from embodied_agent.calibration.compensation_session import (
    CompensationSessionError,
    CompensationStage,
    PlacementCompensationService,
    render_session_report,
)
from embodied_agent.calibration.compensation_store import PlacementCompensationStore
from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.models import BlockObject, TrayObject

CAPTURE = RobotPose(x=0.5, y=0.0, z=0.25)
TRAY_XY = {"RED": (0.40, 0.20), "YELLOW": (0.55, -0.10)}
TRAY_ANGLE = 0.5  # 放前现测的托盘框角（底板层规范角）
BIAS = (0.002, 0.0)  # 执行端恒定偏置：块落点偏 +x 2mm
EXEC_ROTATION_DEG = 0.9  # 执行端引入的块旋转
BLOCK_ANGLE = 1.0


class FakeRobot:
    def __init__(self):
        self.released = False

    async def get_pose(self):
        return CAPTURE

    async def probe(self):
        return True

    async def light(self, on):
        return True

    async def release(self):
        self.released = True
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "name": name, "ok": True, "reason": None} for name in names]

    def compute_place_target_for_tray(self, target, tray_key=None):
        # 测试口径：无 ΔT_mean/补偿，指令位姿 = 目标坐标 + 单位姿态
        return RobotPose(x=target.x, y=target.y, z=target.z)


class FakeMotion:
    def __init__(self):
        self.moves: list[str] = []
        self.places: list[tuple] = []

    async def move_to_target_observation(self):
        self.moves.append("target_obs")
        return True

    async def move_to_source_observation(self):
        self.moves.append("source_obs")
        return True

    async def reobserve_target(self):
        self.moves.append("reobserve")
        return True

    async def return_home(self):
        self.moves.append("home")
        return True

    async def pick_block(self, target):
        return True

    async def place_block(self, target, *, tray_key=None):
        self.places.append((target, tray_key))
        return True


class FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_task2(self):
        return self._motion


class FakeCatalog:
    def __init__(self):
        self.fingerprints = {
            ("source_area_obs", None): "fp_source",
            ("target_area_obs", "tray_floor"): "fp_floor",
            ("target_area_obs", "tray_block_top"): "fp_top",
        }

    def inspect(self, waypoint):
        catalog = self

        class _Inspect:
            def scope(self, purpose=None):
                fingerprint = catalog.fingerprints[(waypoint, purpose)]

                class _Scope:
                    def resolve(self):
                        return SimpleNamespace(fingerprint=fingerprint)

                return _Scope()

        return _Inspect()


class FakeVision:
    def __init__(self):
        self.placed: list[str] = []

    async def probe(self):
        return True

    async def find_tray(self, color, capture_pose, *, waypoint, layer=None, purpose=None):
        x, y = TRAY_XY[color]
        return TrayObject(x=x, y=y, z=0.06, angle=TRAY_ANGLE, capture_pose=CAPTURE, color=color)

    async def find_block(self, color, capture_pose, *, waypoint, layer=None):
        return BlockObject(x=0.3, y=0.1, z=0.05, angle=BLOCK_ANGLE, capture_pose=CAPTURE, color=color)

    def base_position(self, tray):
        return (tray.x, tray.y)


class FakeBackend:
    """复检：块落点 = 托盘中心 + 恒定偏置；块角 = 抓取角 + 执行旋转。

    当前托盘从 motion.places 最后一次放置的 tray_key 推出（服务侧复检只传块色，
    issue #268：框角取放前现测，不再同帧复检）。
    """

    def __init__(self, image_path, motion, *, block_bias=BIAS, exec_rotation=EXEC_ROTATION_DEG, miss_colors=()):
        self.image_path = str(image_path)
        self.motion = motion
        self.block_bias = block_bias
        self.exec_rotation = exec_rotation
        self.miss_colors = set(miss_colors)
        self.purposes: list = []

    async def detect_colors(self, colors, waypoint, capture_pose, *, purpose=None):
        self.purposes.append(purpose)
        block_color = colors[0]
        tray_key = self.motion.places[-1][1]  # "T_RED" -> "RED"
        tray_x, tray_y = TRAY_XY[tray_key.removeprefix("T_")]
        block_objects = []
        if block_color not in self.miss_colors:
            block_objects = [
                SimpleNamespace(
                    x=tray_x + self.block_bias[0],
                    y=tray_y + self.block_bias[1],
                    angle=BLOCK_ANGLE + self.exec_rotation,
                )
            ]
        return {block_color: SimpleNamespace(objects=block_objects, image_path=self.image_path)}


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("VISION_BACKEND", "opencv")
    return AppConfig(_env_file=None)


@pytest.fixture
def harness(tmp_path, config):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"fake-image")
    motion = FakeMotion()
    store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
    service = PlacementCompensationService(
        robot=FakeRobot(),
        vm=None,
        backend=FakeBackend(image, motion),
        catalog=FakeCatalog(),
        store=store,
        config=config,
        motion=FakeMotionManager(motion),
        is_task_busy=lambda: False,
        vision=FakeVision(),
    )
    return SimpleNamespace(service=service, motion=motion, store=store, catalog=service._catalog)


def _start_kwargs(**overrides):
    kwargs = {
        "mode": "learn",
        "rounds": 2,
        "block_colors": ["RED", "YELLOW"],
        "tray_colors": ["RED", "YELLOW"],
        "seed": 7,
    }
    kwargs.update(overrides)
    return kwargs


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
        # 经验 = 实测偏置的负值（应施加的修正量）：全局 -2mm x；
        # yaw 新口径（issue #268）= 块-框相对角取负 = -(1.9 - 0.5) = -1.4°
        experience = view["experience"]
        assert experience["fingerprints_match"] is True
        assert experience["global_mm"][0] == pytest.approx(-2.0, abs=1e-6)
        assert experience["global_mm"][2] == pytest.approx(-1.4, abs=1e-6)
        # provider 热路径同口径
        global_dev, tray_dev = harness.service.compensation_provider("T_RED")
        assert global_dev.dx_m == pytest.approx(-0.002)
        assert tray_dev == CompensationDeviation()

    @pytest.mark.asyncio
    async def test_sample_records_tray_angle_and_transport_rotation(self, harness):
        """样本落盘：框角（学习参考）+ 搬运旋转（诊断）双通道（issue #268）。"""
        await harness.service.start(**_start_kwargs(rounds=1))
        sample = next(s for s in harness.service._samples if s["status"] == "ok")
        assert sample["tray_angle_deg"] == pytest.approx(TRAY_ANGLE)
        assert sample["deviation"]["yaw_err_deg"] == pytest.approx(BLOCK_ANGLE + EXEC_ROTATION_DEG - TRAY_ANGLE)
        assert sample["deviation"]["transport_rotation_deg"] == pytest.approx(EXEC_ROTATION_DEG)

    @pytest.mark.asyncio
    async def test_yaw_outlier_skips_yaw_channel_but_learns_xy(self, tmp_path, config):
        """块-框 yaw 超学习上限（检测伪影）：yaw 不学、XY 照学（issue #268 降级路径）。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        service = PlacementCompensationService(
            robot=FakeRobot(),
            vm=None,
            backend=FakeBackend(image, motion, exec_rotation=12.0),  # 块框 yaw = 12.5-0.5 = 12° > 上限
            catalog=FakeCatalog(),
            store=store,
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(),
        )
        view = await service.start(**_start_kwargs(rounds=1))
        experience = view["experience"]
        assert experience["global_mm"][0] == pytest.approx(-2.0, abs=1e-6)  # XY 照学
        assert experience["global_mm"][2] == pytest.approx(0.0, abs=1e-9)  # yaw 未学
        sample = next(s for s in service._samples if s["status"] == "ok")
        assert sample["yaw_status"] == "skipped_outlier"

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
        restarted = PlacementCompensationService(
            robot=FakeRobot(),
            vm=None,
            backend=harness.service._backend,
            catalog=harness.catalog,
            store=harness.store,
            config=config,
            motion=FakeMotionManager(FakeMotion()),
            is_task_busy=lambda: False,
            vision=FakeVision(),
        )
        assert restarted._session.stage is CompensationStage.RECOVERY_REQUIRED
        await restarted.resolve_recovery()
        assert restarted._session.stage is CompensationStage.IDLE


class TestVerifySession:
    @pytest.mark.asyncio
    async def test_verify_mode_freezes_experience_and_reports_verdict(self, harness):
        view = await harness.service.start(**_start_kwargs(mode="verify", rounds=1))

        assert view["stage"] == CompensationStage.COMPLETE.value
        # 经验保持空（验证模式不学习）
        assert view["experience"]["global_mm"] == pytest.approx([0.0, 0.0, 0.0])
        session_dir = Path(view["session_dir"])
        report = (session_dir / "report.txt").read_text(encoding="utf-8")
        # 2mm 偏置超验收线 → 未通过
        assert "验收判定: 未通过" in report

    @pytest.mark.asyncio
    async def test_verify_passes_within_limits(self, tmp_path, config):
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        motion = FakeMotion()
        service = PlacementCompensationService(
            robot=FakeRobot(),
            vm=None,
            backend=FakeBackend(image, motion, block_bias=(0.0002, 0.0), exec_rotation=0.1),
            catalog=FakeCatalog(),
            store=store,
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(),
        )
        view = await service.start(**_start_kwargs(mode="verify", rounds=1))
        session_dir = Path(view["session_dir"])
        report = (session_dir / "report.txt").read_text(encoding="utf-8")
        assert "验收判定: 通过" in report


class TestFailureHandling:
    @pytest.mark.asyncio
    async def test_recheck_miss_records_failed_sample_and_continues(self, tmp_path, config):
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        motion = FakeMotion()
        service = PlacementCompensationService(
            robot=FakeRobot(),
            vm=None,
            backend=FakeBackend(image, motion, miss_colors={"RED"}),
            catalog=FakeCatalog(),
            store=store,
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(),
        )
        view = await service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["sample_count"] == 2  # RED 复检失败也计入样本（failed），YELLOW 正常
        samples = service._samples
        failed = next(sample for sample in samples if sample["block_color"] == "RED")
        assert failed["status"] == "failed"
        assert failed["fail_code"] == "recheck_missed"

    @pytest.mark.asyncio
    async def test_precheck_rejects_vm_backend(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VISION_BACKEND", "vm")
        config = AppConfig(_env_file=None)
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeMotion()
        service = PlacementCompensationService(
            robot=FakeRobot(),
            vm=None,
            backend=FakeBackend(image, motion),
            catalog=FakeCatalog(),
            store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(),
        )
        with pytest.raises(CompensationSessionError, match="预检"):
            await service.start(**_start_kwargs())

    @pytest.mark.asyncio
    async def test_cancel_from_waiting_reset(self, harness):
        await harness.service.start(**_start_kwargs())
        view = await harness.service.cancel()
        assert view["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None


class TestProviderFingerprints:
    @pytest.mark.asyncio
    async def test_fingerprint_change_disables_compensation(self, harness):
        await harness.service.start(**_start_kwargs(rounds=1))  # 1 轮直接完成
        harness.catalog.fingerprints[("source_area_obs", None)] = "fp_source_v2"
        harness.service.refresh_state()
        global_dev, tray_dev = harness.service.compensation_provider("T_RED")
        assert global_dev == CompensationDeviation()
        assert tray_dev == CompensationDeviation()

    @pytest.mark.asyncio
    async def test_layer_toggle(self, harness):
        await harness.service.start(**_start_kwargs(rounds=1))
        harness.service.set_layers(global_active=False)
        global_dev, tray_dev = harness.service.compensation_provider("T_RED")
        assert global_dev == CompensationDeviation()
        assert tray_dev == CompensationDeviation()  # 托盘残差本就为零（单一样本）
        harness.service.set_layers(global_active=True, tray_active=False)
        global_dev, _ = harness.service.compensation_provider("T_RED")
        assert global_dev.dx_m == pytest.approx(-0.002)


class TestReportRendering:
    def test_report_lists_failed_and_ok_samples(self):
        samples = [
            {
                "round": 1,
                "block_color": "RED",
                "tray_color": "BLUE",
                "mode": "verify",
                "status": "failed",
                "fail_reason": "复检消歧失败",
            },
            {
                "round": 1,
                "block_color": "GREEN",
                "tray_color": "YELLOW",
                "mode": "verify",
                "status": "ok",
                "deviation": {
                    "dx_mm": 0.2,
                    "dy_mm": -0.1,
                    "magnitude_mm": 0.224,
                    "yaw_err_deg": 0.3,
                    "transport_rotation_deg": 0.4,
                },
            },
        ]
        report = render_session_report(
            samples, meta={"mode": "verify", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "失败（复检消歧失败）" in report
        assert "GREEN→YELLOW" in report
        assert "块框 yaw +0.30°" in report
        assert "搬运旋转 +0.40°" in report


class TestGripAngleRegression:
    """落点偏差 vs 抓取角回归诊断（issue #268）：吸盘带载偏心的零成本测量通道。"""

    @staticmethod
    def _samples_with_rotating_bias(n: int, amplitude_mm: float, *, span_deg: float = 80.0):
        """构造偏差向量随抓取角旋转的合成样本：dev = 均值 + R(-θ)·v。"""
        samples = []
        v = (amplitude_mm, amplitude_mm / 5.0)
        for i in range(n):
            theta = -span_deg / 2 + span_deg * i / max(n - 1, 1)
            rad = math.radians(theta)
            dx = 0.5 + v[0] * math.cos(rad) + v[1] * math.sin(rad)
            dy = -0.4 - v[0] * math.sin(rad) + v[1] * math.cos(rad)
            samples.append(
                {
                    "round": 1,
                    "block_color": "RED",
                    "tray_color": "BLUE",
                    "mode": "learn",
                    "status": "ok",
                    "accepted": True,
                    "pick_angle_deg": theta,
                    "deviation": {
                        "dx_mm": dx,
                        "dy_mm": dy,
                        "magnitude_mm": math.hypot(dx, dy),
                        "yaw_err_deg": 0.0,
                        "transport_rotation_deg": 0.0,
                    },
                }
            )
        return samples

    def test_significant_rotating_bias_estimates_amplitude(self):
        samples = self._samples_with_rotating_bias(12, 1.5)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断" in report
        assert "偏心幅值估计 1.5" in report  # 幅值还原到 0.1mm 精度
        assert "显著" in report

    def test_flat_deviation_reports_not_significant(self):
        samples = self._samples_with_rotating_bias(12, 0.02)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断: 未见显著旋转耦合" in report

    def test_insufficient_span_or_count_is_honest(self):
        samples = self._samples_with_rotating_bias(3, 1.5, span_deg=10.0)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断: 数据不足" in report
