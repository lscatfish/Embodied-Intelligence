"""HomographySweepService 状态机直测（issue #283）。

此前 493 行的扫点会话服务只被 tests/vision/test_calibration_api.py 经 FastAPI
TestClient 覆盖——anchor/finish 这类纯状态推进也要起 HTTP client + mock ctx.vision。
本文件在 agent 级直接注入 fake 依赖驱动状态机，interface 即测试面：
start → anchor → sweep → review(exclude) → finish 的相位守卫、越界、质量门全部在此断言。

放在 tests/vision/ 而非 issue 原文的 tests/agent/：sweep 内部 cv2.imread 真实读图，
本文件与既有 homography 测试同域（tests/vision/ 已统一 cv2 importorskip 口径）。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.calibration.grid_shapes import resolve_shape  # noqa: E402
from embodied_agent.calibration.homography_catalog import HomographyCatalog  # noqa: E402
from embodied_agent.calibration.homography_sweep import (  # noqa: E402
    HomographySessionError,
    HomographySweepService,
)
from embodied_agent.calibration.tool_tip import tip_offset_world  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion  # noqa: E402

OBS = RobotPose(x=0.3, y=0.1, z=0.15)
# anchor 预备位：吸盘贴块顶，比观察位低 60mm（> 默认 anchor_min_drop_m=50mm）
ANCHOR_POSE = RobotPose(x=0.32, y=0.12, z=0.09)
PURPOSE_WAYPOINT = "target_area_obs"
PLAIN_WAYPOINT = "scene_obs"
STEP_MM = 25.0


class FakeRobot:
    """状态驱动的机械臂 fake：move_to/goto_waypoint 改当前位姿，get_pose 读回。"""

    def __init__(self, pose: RobotPose = ANCHOR_POSE):
        self.pose = pose
        self.moves: list[RobotPose] = []
        self.waypoint_visits: list[str] = []

    async def get_pose(self) -> RobotPose:
        return self.pose

    async def move_to(self, pose: RobotPose, speed_gear=None) -> bool:
        self.pose = pose
        self.moves.append(pose)
        return True

    async def goto_waypoint(self, name: str, speed_gear=None) -> bool:
        self.waypoint_visits.append(name)
        self.pose = _WAYPOINTS.get(name) or OBS
        return True

    async def go_home(self, speed_gear=None) -> bool:
        return True


_WAYPOINTS = {PLAIN_WAYPOINT: OBS, PURPOSE_WAYPOINT: OBS, "source_area_obs": OBS}


class FakeWaypoints:
    def get(self, name: str):
        return _WAYPOINTS.get(name)


class FakeDetection:
    """检测 fake：按调用序返回可控命中/空检，像素随扫点偏移展开（保证单应非退化）。

    detect 的返回契约与 DetectionService 一致：(detections, profile_status)。
    """

    def __init__(self, *, profile_status: str = "calibrated"):
        self.profile_status = profile_status
        self.fail_indices: set[int] = set()
        self.calls = 0

    def detect(self, image, color, waypoint, *, policy=None):
        index = self.calls
        self.calls += 1
        if index in self.fail_indices:
            return ([], self.profile_status)
        # 像素随点序展开：与 world 构成非退化线性映射，finish 可解出单应
        offsets = resolve_shape("grid3x3").offsets(STEP_MM / 1000.0)
        dx, dy = offsets[index % len(offsets)]
        center_u = 320.0 + dx * 4000.0
        center_v = 240.0 + dy * 4000.0
        det = {
            "center_u": center_u,
            "center_v": center_v,
            "angle_deg": 0.0,
            "area": 3600.0,
            "corners_px": [
                [center_u - 30, center_v - 30],
                [center_u + 30, center_v - 30],
                [center_u + 30, center_v + 30],
                [center_u - 30, center_v + 30],
            ],
        }
        return ([det], self.profile_status)


class FakeVision:
    def __init__(self, image_path: str):
        self.image_path = image_path
        self.captures = 0
        self.reloaded: list[str] = []
        self.removed: list[str] = []
        self.capture_error: Exception | None = None
        self.capture_returns_empty = False

    async def capture_task_card(self) -> str:
        if self.capture_error is not None:
            raise self.capture_error
        self.captures += 1
        return "" if self.capture_returns_empty else self.image_path

    def reload_calibration(self, waypoint: str) -> None:
        self.reloaded.append(waypoint)

    def remove_calibration(self, waypoint: str) -> None:
        self.removed.append(waypoint)


class FakeContext:
    def __init__(self, vision: FakeVision):
        self.vision = vision


class Harness:
    def __init__(self, service, robot, detection, vision, tmp_path):
        self.service = service
        self.robot = robot
        self.detection = detection
        self.vision = vision
        self.tmp_path = tmp_path

    async def reach_sweep(self, *, waypoint=PLAIN_WAYPOINT, purpose=None, shape_name="grid3x3"):
        await self.service.start(
            waypoint=waypoint,
            layer_name="L1",
            color="红",
            grid_step_mm=STEP_MM,
            shape_name=shape_name,
            purpose=purpose,
        )
        await self.service.anchor()

    async def sweep_all(self, total: int):
        for _ in range(total):
            await self.service.sweep()


@pytest.fixture
def harness(tmp_path):
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    image[:] = (40, 40, 40)
    cv2.imwrite(str(img_dir / "00_test.jpeg"), image)
    image_path = str(img_dir / "00_test.jpeg")

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"

    robot = FakeRobot()
    detection = FakeDetection()
    vision = FakeVision(image_path)

    # 生产组合根本身（cli.register_homography_catalog_subscribers，issue #401）：
    # 热更新由 catalog 订阅者列表承担，不在 HomographySweepService 内部——后者只消费
    # 注入的 catalog。harness 复用生产注册函数而非复刻接线，finish 后视觉侧才收得到热更新。
    from unittest.mock import MagicMock

    from embodied_agent.cli import register_homography_catalog_subscribers

    catalog = HomographyCatalog(tmp_path / "homography")
    register_homography_catalog_subscribers(
        catalog,
        vision=vision,
        placement_correction=MagicMock(),
        placement_compensation=MagicMock(),
    )

    service = HomographySweepService(
        robot=robot,
        waypoints=FakeWaypoints(),
        get_context=lambda: FakeContext(vision),
        detection=detection,
        config=cfg,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        catalog=catalog,
    )
    return Harness(service, robot, detection, vision, tmp_path)


class TestStart:
    @pytest.mark.asyncio
    async def test_start_enters_anchor_phase(self, harness):
        result = await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        assert result["phase"] == "anchor"
        assert result["total_points"] == 9
        assert harness.service.session_view()["phase"] == "anchor"

    @pytest.mark.asyncio
    async def test_no_session_reports_inactive(self, harness):
        assert harness.service.session_view() == {"active": False}

    @pytest.mark.asyncio
    async def test_unknown_purpose_rejected(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(
                waypoint=PURPOSE_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM, purpose="nope"
            )
        assert "未知层用途" in str(exc.value)

    @pytest.mark.asyncio
    async def test_purpose_waypoint_requires_purpose(self, harness):
        """用途观察位必须显式指定用途（issue #159 零跨用途回退）。"""
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(waypoint=PURPOSE_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        assert "必须指定层用途" in str(exc.value)

    @pytest.mark.asyncio
    async def test_purpose_rejected_on_plain_waypoint(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(
                waypoint=PLAIN_WAYPOINT,
                layer_name="L1",
                color="红",
                grid_step_mm=STEP_MM,
                purpose="tray_floor",
            )
        assert "不支持用途层标定" in str(exc.value)

    @pytest.mark.asyncio
    async def test_untaught_waypoint_rejected(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(waypoint="never_taught", layer_name="L1", color="红", grid_step_mm=STEP_MM)
        assert "未示教" in str(exc.value)

    @pytest.mark.asyncio
    async def test_unknown_shape_rejected(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(
                waypoint=PLAIN_WAYPOINT,
                layer_name="L1",
                color="红",
                grid_step_mm=STEP_MM,
                shape_name="grid99",
            )
        assert "未知网格形状" in str(exc.value)

    @pytest.mark.asyncio
    async def test_existing_session_conflicts_409(self, harness):
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L2", color="蓝", grid_step_mm=STEP_MM)
        assert exc.value.status_code == 409
        assert exc.value.detail["session"]["layer_name"] == "L1"

    @pytest.mark.asyncio
    async def test_force_replaces_existing_session(self, harness):
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        await harness.service.start(
            waypoint=PLAIN_WAYPOINT, layer_name="L2", color="蓝", grid_step_mm=STEP_MM, force=True
        )
        assert harness.service.session_view()["layer_name"] == "L2"

    @pytest.mark.asyncio
    async def test_shape_choice_drives_total_points(self, harness):
        result = await harness.service.start(
            waypoint=PLAIN_WAYPOINT,
            layer_name="L1",
            color="红",
            grid_step_mm=STEP_MM,
            shape_name="cross5",
        )
        assert result["total_points"] == 5
        assert len(harness.service.session_view()["records"]) == 5


class TestAnchor:
    @pytest.mark.asyncio
    async def test_anchor_records_pose_and_returns_to_observation(self, harness):
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        result = await harness.service.anchor()
        assert result["phase"] == "sweep"
        assert result["anchor"] == {"x": ANCHOR_POSE.x, "y": ANCHOR_POSE.y, "z": ANCHOR_POSE.z}
        # 记录 anchor 后自动回观察位（后续扫点以观察位为网格中心）
        assert harness.robot.waypoint_visits == [PLAIN_WAYPOINT]

    @pytest.mark.asyncio
    async def test_anchor_requires_anchor_phase(self, harness):
        await harness.reach_sweep()
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.anchor()
        assert "当前阶段不允许 anchor" in str(exc.value)

    @pytest.mark.asyncio
    async def test_anchor_without_session_rejected(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.anchor()
        assert "未开始标定会话" in str(exc.value)

    @pytest.mark.asyncio
    async def test_anchor_rejects_arm_still_at_observation(self, harness):
        """issue #190 撞机防线：臂没降到物块正上方就 anchor，会把相机高度当块顶。"""
        harness.robot.pose = RobotPose(x=0.32, y=0.12, z=OBS.z - 0.01)  # 只低 10mm < 50mm
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.anchor()
        assert "臂还在观察位附近" in str(exc.value)
        # 拒绝后停在 anchor 阶段，移臂即可重试
        assert harness.service.session_view()["phase"] == "anchor"

    @pytest.mark.asyncio
    async def test_anchor_retry_succeeds_after_lowering(self, harness):
        harness.robot.pose = RobotPose(x=0.32, y=0.12, z=OBS.z - 0.01)
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        with pytest.raises(HomographySessionError):
            await harness.service.anchor()
        harness.robot.pose = ANCHOR_POSE
        assert (await harness.service.anchor())["phase"] == "sweep"

    @pytest.mark.asyncio
    async def test_anchor_compensates_tool_tip_when_calibrated(self, harness):
        """issue #291 工具刚体标定：有 t̄ 时 anchor 写杯尖（物块中心）XY——
        补偿量 = R(锚点真实姿态)·t̄ 的世界 XY；无 t̄ 时维持法兰 XY（见上一条测试）。"""
        quaternion = rpy_to_quaternion(np.pi, 0.0, -np.pi / 2)
        harness.robot.pose = RobotPose(
            x=0.32, y=0.12, z=0.09, qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3]
        )
        tool_tip = (0.008, -0.005, -0.15)
        harness.service._tool_tip_reader = lambda: tool_tip
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        result = await harness.service.anchor()
        offset = tip_offset_world(quaternion, tool_tip)
        assert result["anchor"]["x"] == pytest.approx(0.32 + offset[0], abs=1e-9)
        assert result["anchor"]["y"] == pytest.approx(0.12 + offset[1], abs=1e-9)
        assert result["anchor"]["z"] == pytest.approx(0.09, abs=1e-9)  # z 语义不变（≈物块顶面）
        # 倾斜杯尖的水平补偿非零，且量级 = t̄ 水平分量
        assert abs(offset[0]) + abs(offset[1]) > 0.005


class TestSweep:
    @pytest.mark.asyncio
    async def test_sweep_before_anchor_rejected(self, harness):
        await harness.service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep()
        assert "请先完成 anchor 对齐确认" in str(exc.value)

    @pytest.mark.asyncio
    async def test_sweep_confirms_and_synthesizes_world_point(self, harness):
        """平移恒等式：world = anchor_xy + (P_obs − Pᵢ)，Pᵢ 取移动后实测位姿。"""
        await harness.reach_sweep()
        result = await harness.service.sweep()
        assert result["status"] == "confirmed"
        dx, dy = resolve_shape("grid3x3").offsets(STEP_MM / 1000.0)[0]
        assert result["world_xy"] == pytest.approx(
            [(ANCHOR_POSE.x + OBS.x - (OBS.x + dx)) * 1000.0, (ANCHOR_POSE.y + OBS.y - (OBS.y + dy)) * 1000.0]
        )
        assert result["collected"] == 1
        assert result["phase"] == "sweep"

    @pytest.mark.asyncio
    async def test_sweep_moves_to_grid_offset(self, harness):
        await harness.reach_sweep()
        await harness.service.sweep()
        dx, dy = resolve_shape("grid3x3").offsets(STEP_MM / 1000.0)[0]
        assert (harness.robot.moves[-1].x, harness.robot.moves[-1].y) == pytest.approx((OBS.x + dx, OBS.y + dy))

    @pytest.mark.asyncio
    async def test_sweep_index_out_of_range_rejected(self, harness):
        await harness.reach_sweep()
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep(index=9)
        assert "点序号越界" in str(exc.value)

    @pytest.mark.asyncio
    async def test_detection_failure_skips_point_without_error(self, harness):
        """检测失败不报错——自动跳过，前端可指定 index 重扫。"""
        harness.detection.fail_indices = {0}
        await harness.reach_sweep()
        result = await harness.service.sweep()
        assert result["status"] == "skipped"
        assert "档案可能已因光照变化失效" in result["fail_reason"]
        assert result["collected"] == 1  # 游标照常推进

    @pytest.mark.asyncio
    async def test_failure_message_differs_without_profile(self, harness):
        harness.detection.profile_status = "default"
        harness.detection.fail_indices = {0}
        await harness.reach_sweep()
        result = await harness.service.sweep()
        assert "无颜色档案，使用默认阈值" in result["fail_reason"]

    @pytest.mark.asyncio
    async def test_full_sweep_enters_review(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        assert harness.service.session_view()["phase"] == "review"

    @pytest.mark.asyncio
    async def test_cursorless_sweep_rejected_in_review(self, harness):
        """扫完全部点后无参数再 sweep，应得可操作的「已扫完，请 finish」提示。"""
        await harness.reach_sweep()
        await harness.sweep_all(9)
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep()
        assert "已扫完" in str(exc.value)

    @pytest.mark.asyncio
    async def test_explicit_out_of_range_index_rejected(self, harness):
        """显式传坏 index 仍是「点序号越界」——与 #286 的「已扫完」属两类错误，不得合并。"""
        await harness.reach_sweep()
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep(index=9)
        assert "点序号越界" in str(exc.value)

    @pytest.mark.asyncio
    async def test_indexed_rescan_allowed_in_review(self, harness):
        """review 阶段仍可指定 index 重扫（补救失败点），且不推进游标。"""
        harness.detection.fail_indices = {3}
        await harness.reach_sweep()
        await harness.sweep_all(9)
        harness.detection.fail_indices = set()
        result = await harness.service.sweep(index=3)
        assert result["status"] == "confirmed"
        assert result["collected"] == 9
        assert harness.service.session_view()["phase"] == "review"

    @pytest.mark.asyncio
    async def test_capture_failure_maps_to_502(self, harness):
        await harness.reach_sweep()
        harness.vision.capture_error = RuntimeError("VM 掉线")
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep()
        assert exc.value.status_code == 502
        assert "CAPTURE 失败" in str(exc.value)

    @pytest.mark.asyncio
    async def test_empty_image_path_rejected(self, harness):
        await harness.reach_sweep()
        harness.vision.capture_returns_empty = True
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.sweep()
        assert "未等到新图片" in str(exc.value)


class TestExclude:
    @pytest.mark.asyncio
    async def test_exclude_marks_record(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        harness.service.exclude(2)
        record = harness.service.session_view()["records"][2]
        assert record["status"] == "skipped"
        assert record["excluded"] is True

    @pytest.mark.asyncio
    async def test_exclude_only_in_review(self, harness):
        await harness.reach_sweep()
        await harness.service.sweep()
        with pytest.raises(HomographySessionError) as exc:
            harness.service.exclude(0)
        assert "仅复核（review）阶段可用" in str(exc.value)

    @pytest.mark.asyncio
    async def test_exclude_rejects_non_confirmed(self, harness):
        harness.detection.fail_indices = {4}
        await harness.reach_sweep()
        await harness.sweep_all(9)
        with pytest.raises(HomographySessionError) as exc:
            harness.service.exclude(4)
        assert "非 confirmed" in str(exc.value)

    @pytest.mark.asyncio
    async def test_exclude_index_out_of_range(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        with pytest.raises(HomographySessionError) as exc:
            harness.service.exclude(99)
        assert "点序号越界" in str(exc.value)

    @pytest.mark.asyncio
    async def test_rescan_clears_excluded_flag(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        harness.service.exclude(5)
        await harness.service.sweep(index=5)
        record = harness.service.session_view()["records"][5]
        assert record["status"] == "confirmed"
        assert record["excluded"] is False


class TestFinish:
    @pytest.mark.asyncio
    async def test_finish_publishes_layer_and_clears_session(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        result = await harness.service.finish()
        assert result["ok"] is True
        assert result["point_count"] == 9
        assert result["warnings"] == []
        # 会话清空，热更新已通知视觉后端
        assert harness.service.session_view() == {"active": False}
        assert harness.vision.reloaded == [PLAIN_WAYPOINT]

    @pytest.mark.asyncio
    async def test_finish_rejects_insufficient_pairs(self, harness):
        harness.detection.fail_indices = set(range(6))  # 仅 3 点 confirmed
        await harness.reach_sweep()
        await harness.sweep_all(9)
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.finish()
        assert "点对不足" in str(exc.value)
        # 拒绝后会话保留，可重扫救场
        assert harness.service.session_view()["active"] is True

    @pytest.mark.asyncio
    async def test_finish_warns_on_low_confirmed_ratio(self, harness):
        """issue #190 质量门：覆盖率偏低只告警不阻断（保持可救场）。"""
        harness.detection.fail_indices = {0, 1, 2, 3, 4}  # 4 点 confirmed，刚够求解
        await harness.reach_sweep()
        await harness.sweep_all(9)
        result = await harness.service.finish()
        assert result["ok"] is True
        assert any("低于" in warning for warning in result["warnings"])

    @pytest.mark.asyncio
    async def test_finish_warns_when_anchor_z_near_observation(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        result = await harness.service.finish(anchor_z=OBS.z - 0.01)
        assert any("疑似在观察位做的 anchor" in warning for warning in result["warnings"])

    @pytest.mark.asyncio
    async def test_finish_honours_anchor_z_override(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        await harness.service.finish(anchor_z=0.077)
        layer = HomographyCatalog(harness.tmp_path / "homography").inspect(PLAIN_WAYPOINT).scope(None).resolve("L1")
        assert layer.anchor_z == pytest.approx(0.077)

    @pytest.mark.asyncio
    async def test_finish_writes_layer_into_purpose_folder(self, harness):
        """用途即目录（issue #159）：带 purpose 的会话把层写进对应子文件夹。"""
        await harness.reach_sweep(waypoint=PURPOSE_WAYPOINT, purpose="tray_floor")
        await harness.sweep_all(9)
        result = await harness.service.finish()
        assert result["purpose"] == "tray_floor"
        scope = HomographyCatalog(harness.tmp_path / "homography").inspect(PURPOSE_WAYPOINT).scope("tray_floor")
        assert scope.resolve("L1").ref.name == "L1"

    @pytest.mark.asyncio
    async def test_finish_without_session_rejected(self, harness):
        with pytest.raises(HomographySessionError) as exc:
            await harness.service.finish()
        assert "未开始标定会话" in str(exc.value)

    @pytest.mark.asyncio
    async def test_excluded_points_not_used_in_solve(self, harness):
        await harness.reach_sweep()
        await harness.sweep_all(9)
        harness.service.exclude(0)
        harness.service.exclude(1)
        result = await harness.service.finish()
        assert result["point_count"] == 7


class TestRobotNotInjected:
    @pytest.mark.asyncio
    async def test_anchor_reports_503_without_robot(self, tmp_path):
        cfg = AppConfig(_env_file=None)
        robot = FakeRobot()
        service = HomographySweepService(
            robot=None,
            waypoints=FakeWaypoints(),
            get_context=lambda: None,
            detection=FakeDetection(),
            config=cfg,
            motion=MotionManager(
                MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
                robot,
            ),
            catalog=HomographyCatalog(tmp_path / "homography"),
        )
        await service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        with pytest.raises(HomographySessionError) as exc:
            await service.anchor()
        assert exc.value.status_code == 503

    @pytest.mark.asyncio
    async def test_start_reports_503_without_motion(self, tmp_path):
        service = HomographySweepService(
            robot=FakeRobot(),
            waypoints=FakeWaypoints(),
            get_context=lambda: None,
            detection=FakeDetection(),
            config=AppConfig(_env_file=None),
            motion=None,
            catalog=HomographyCatalog(tmp_path / "homography"),
        )
        with pytest.raises(HomographySessionError) as exc:
            await service.start(waypoint=PLAIN_WAYPOINT, layer_name="L1", color="红", grid_step_mm=STEP_MM)
        assert exc.value.status_code == 503
        # 失败不留半截会话
        assert service.session_view() == {"active": False}
