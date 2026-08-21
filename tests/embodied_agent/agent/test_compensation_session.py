"""放置自动补偿校正会话测试（issue #265）：fake robot/vision/motion/backend 注入。"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from testkit_data import HOME

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import publish_synthetic_model  # noqa: E402

from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation  # noqa: E402
from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.calibration.compensation import (  # noqa: E402
    SharedYawEstimator,
    ToolPushCorrection,
    apply_world_compensation,
)
from embodied_agent.calibration.compensation_session import (  # noqa: E402
    CompensationSample,
    CompensationSession,
    CompensationSessionError,
    CompensationStage,
    PlacementCompensationService,
    PlacementDeviation,
    build_session_view,
    render_session_report,
)
from embodied_agent.calibration.compensation_store import ExperienceState, PlacementCompensationStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.robot.placement_composition import (  # noqa: E402
    PlacementCorrectionStack,
    compose_place_pose,
)
from embodied_agent.robot.placement_math import wrap_yaw_deviation_deg  # noqa: E402
from embodied_agent.vision.models import BlockObject, TrayObject  # noqa: E402
from embodied_agent.vision.service import DISAMBIGUATE_THRESHOLD_M, PlacementMeasurement  # noqa: E402
from robot_protocol.pose import (  # noqa: E402
    RobotPose,
    quaternion_angle_deg,
    quaternion_multiply,
    rotate_vector,
    rpy_to_quaternion,
)


def _camera_store(tmp_path) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore（#590 全局模型单指纹）。"""
    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    publish_synthetic_model(store)
    return store


_CAPTURE_QUATERNION = rpy_to_quaternion(0.0, math.pi, math.radians(-90.0))
CAPTURE = RobotPose(
    x=0.5,
    y=0.0,
    z=0.25,
    qw=_CAPTURE_QUATERNION[0],
    qx=_CAPTURE_QUATERNION[1],
    qy=_CAPTURE_QUATERNION[2],
    qz=_CAPTURE_QUATERNION[3],
)
TRAY_XY = {"RED": (0.40, 0.20), "YELLOW": (0.55, -0.10), "BLUE": (0.48, 0.05)}
_BOARD_CENTER = (
    sum(point[0] for point in TRAY_XY.values()) / len(TRAY_XY),
    sum(point[1] for point in TRAY_XY.values()) / len(TRAY_XY),
)
TRAY_ANGLE = 0.5  # 放前现测的托盘框角（底板层规范角）
BIAS = (0.002, 0.0)  # 物理偏置：块落点偏 +x 2mm
EXEC_ROTATION_DEG = 0.9  # 执行端引入的块旋转
BLOCK_ANGLE = 1.0


def _world_heading_deg(pose: RobotPose) -> float:
    """从最终法兰位姿观测工具 x 轴在世界 XY 平面的朝向。"""
    axis = rotate_vector(pose.quaternion, (1.0, 0.0, 0.0))
    return math.degrees(math.atan2(axis[1], axis[0]))


class FakeRobot:
    """fake 机器人：I/O 由测试替身承担，放置数学调用生产纯合成。

    闭环语义（issue #272/#285）：stack_provider 由 _wire 在服务构建后整体注入；
    applied 只记录测试物理模型需要的世界系补偿，不参与位姿数学。生产合成变更时，
    收敛测试会直接经过同一 compose_place_pose 实现。
    """

    def __init__(self, *, tracking_yaw_offset_deg: float = 0.0):
        self.released = False
        self.stack_provider = lambda _tray_key: PlacementCorrectionStack()
        self.applied = (0.0, 0.0, 0.0)
        self.last_commanded_pose = None
        # 命令≠执行的跟踪差旋钮（ADR 0013 数据纪律）：>0 时放置后 GETPOSE 返回
        # 命令位姿叠加世界系 yaw 偏移的执行侧位姿
        self.tracking_yaw_offset_deg = tracking_yaw_offset_deg

    async def get_pose(self):
        if self.last_commanded_pose is None:
            return CAPTURE
        return apply_world_compensation(
            self.last_commanded_pose, dx_m=0.0, dy_m=0.0, yaw_deg=self.tracking_yaw_offset_deg
        )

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
        stack = self.stack_provider(tray_key)
        baseline = compose_place_pose(target, stack.without_compensation())
        pose = compose_place_pose(target, stack)
        yaw_delta = (_world_heading_deg(pose) - _world_heading_deg(baseline) + 180.0) % 360.0 - 180.0
        self.applied = (
            pose.x - baseline.x,
            pose.y - baseline.y,
            yaw_delta,
        )
        self.last_commanded_pose = pose
        return pose


class FakeMotion:
    def __init__(self):
        self.moves: list[str] = []
        self.places: list[tuple] = []
        self.picks: list = []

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
        self.moves.append(HOME)
        return True

    async def pick_block(self, target):
        self.picks.append(target)
        return True

    async def place_block(self, target, *, tray_key=None):
        self.places.append((target, tray_key))
        return True


class FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_task2(self):
        return self._motion


class FakeVision:
    """fake 视觉（单 adapter，issue #310）：find_tray_detailed 与生产同形 + 落槽测量。

    守卫测试旋钮（issue #272）：
    - extra_candidates: color → [(x, y, angle)]，注入同色额外候选（歧义场景）；
    - position_overrides: color → [(x, y), ...]，该托盘逐次检出的位置序列（末值保持）；
    - angle_overrides: color → [angle, ...]，该托盘逐次检出的框角序列（末值保持）；
    - not_found: True 时目标区全盲（托盘未就位场景，issue #277）。
    复检旋钮（原 FakeBackend 物理闭环）：block_bias 世界系物理偏置 / tool_bias 工具朝向系
    物理偏置 / exec_rotation 执行旋转 / miss_colors 复检漏检；块落点 = 托盘中心 +
    物理偏置 + 已施加补偿（块随法兰刚性跟随）。
    force_failure：直接指定测量失败类别（interface 级注入）；evidence_missing：证据帧缺失。
    容差判定归生产 measure_placement（tests/vision/test_measure_placement.py 覆盖），
    fake 不复制该规则——检出即 failure=None。
    """

    def __init__(
        self,
        *,
        extra_candidates=None,
        position_overrides=None,
        angle_overrides=None,
        not_found=False,
        image_path=None,
        motion=None,
        block_bias=BIAS,
        tool_bias=None,
        exec_rotation=EXEC_ROTATION_DEG,
        miss_colors=(),
        force_failure=None,
        evidence_missing=False,
        board_offset=(0.0, 0.0),
        board_rotation_deg=0.0,
        block_positions=None,
        table_touch_z=None,
        block_height=None,
    ):
        self.placed: list[str] = []
        self.extra_candidates = extra_candidates or {}
        self.position_overrides = position_overrides or {}
        self.angle_overrides = angle_overrides or {}
        self.not_found = not_found
        self._image_path = str(image_path) if image_path is not None else None
        self._motion = motion
        self._block_bias = block_bias
        self._tool_bias = tool_bias
        self._exec_rotation = exec_rotation
        self._miss_colors = set(miss_colors)
        self._force_failure = force_failure
        self._evidence_missing = evidence_missing
        # 会话内板跟随测试旋钮（ADR 0013）：board_offset = 整板平移量（米）、
        # board_rotation_deg = 整板绕 constellation 质心旋转（度，issue #547 转板场景），
        # find_tray_detailed / detect_trays_multi / measure_placement 一致施加；
        # block_positions = 目标区已放块观测（仅中心进 constellation 用）
        self.board_offset = board_offset
        self.board_rotation_deg = board_rotation_deg
        self.block_positions = block_positions or {}
        # #590 台面存档 seam：None = VM 后端无存档（抓放 z 语义保持原样）
        self._table_touch_z = table_touch_z
        # #660 块高 seam（全触摸链）：None = VM 后端无存档
        self._block_height_m = block_height
        self.robot = None  # _wire 接线：读取已施加补偿

    def _board_point(self, x: float, y: float) -> tuple[float, float]:
        """整板刚体运动：绕 constellation 质心旋转后再平移（物理一致）。"""
        theta = math.radians(self.board_rotation_deg)
        dx, dy = x - _BOARD_CENTER[0], y - _BOARD_CENTER[1]
        x, y = (
            _BOARD_CENTER[0] + dx * math.cos(theta) - dy * math.sin(theta),
            _BOARD_CENTER[1] + dx * math.sin(theta) + dy * math.cos(theta),
        )
        return x + self.board_offset[0], y + self.board_offset[1]

    def _board_angle(self) -> float:
        """整板框角随旋转真实叠加（板随动）。"""
        return TRAY_ANGLE + self.board_rotation_deg

    def bind_recheck(self, *, image_path, motion) -> None:
        """测试基建接线：复检闭环所需的图像证据与放置记录。"""
        self._image_path = str(image_path)
        self._motion = motion

    async def probe(self):
        return True

    def _next(self, overrides: dict, color: str):
        values = overrides.get(color)
        if not values:
            return None
        return values.pop(0) if len(values) > 1 else values[0]

    async def find_tray_detailed(self, color, capture_pose, *, waypoint, layer=None, purpose=None, exclude_near=None):
        if self.not_found:
            return SimpleNamespace(selected=None, candidates=[], selection_reason="not_found")
        x, y = self._next(self.position_overrides, color) or TRAY_XY[color]
        x, y = self._board_point(x, y)
        angle = self._next(self.angle_overrides, color)
        if angle is None:
            angle = self._board_angle()
        tray = TrayObject(x=x, y=y, z=0.06, angle=angle, capture_pose=CAPTURE, color=color)
        candidates = [SimpleNamespace(excluded=False, obj=tray)]
        for extra_x, extra_y, extra_angle in self.extra_candidates.get(color, []):
            extra_x, extra_y = self._board_point(extra_x, extra_y)
            candidates.append(
                SimpleNamespace(
                    excluded=False,
                    obj=TrayObject(
                        x=extra_x,
                        y=extra_y,
                        z=0.06,
                        angle=extra_angle,
                        capture_pose=CAPTURE,
                        color=color,
                    ),
                )
            )
        # exclude_near（issue #310）：与生产同一阈值的就近排除（I/O 整形，非状态转换）
        for point in exclude_near or ():
            for candidate in candidates:
                if (
                    not candidate.excluded
                    and math.hypot(candidate.obj.x - point[0], candidate.obj.y - point[1]) < DISAMBIGUATE_THRESHOLD_M
                ):
                    candidate.excluded = True
                    candidate.reason = "near_placed_object"
        return SimpleNamespace(selected=tray, candidates=candidates, selection_reason="first_available")

    async def detect_trays_multi(self, colors, capture_pose, *, waypoint):
        """全板观测 fake：返回各槽 先验 + board_offset（整板平移物理一致）。"""
        if self.not_found:
            return {color: [] for color in colors}
        result = {}
        for color in colors:
            if color not in TRAY_XY:
                continue
            x, y = self._board_point(*TRAY_XY[color])
            result[color] = [
                TrayObject(
                    x=x,
                    y=y,
                    z=0.06,
                    angle=self._board_angle(),
                    capture_pose=CAPTURE,
                    color=color,
                )
            ]
        return result

    async def detect_blocks_multi(self, colors, capture_pose, *, waypoint, purpose=None):
        """目标区已放块观测 fake：block_positions 注入（键为块色）。"""
        result = {}
        for color in colors:
            position = self.block_positions.get(color)
            result[color] = (
                [
                    BlockObject(
                        x=position[0], y=position[1], z=0.05, angle=BLOCK_ANGLE, capture_pose=CAPTURE, color=color
                    )
                ]
                if position is not None
                else []
            )
        return result

    async def find_tray(self, color, capture_pose, *, waypoint, layer=None, purpose=None):
        return (await self.find_tray_detailed(color, capture_pose, waypoint=waypoint)).selected

    async def find_block(self, color, capture_pose, *, waypoint, layer=None):
        return BlockObject(x=0.3, y=0.1, z=0.05, angle=BLOCK_ANGLE, capture_pose=CAPTURE, color=color)

    def base_position(self, tray):
        return (tray.x, tray.y)

    def table_plane_touch_z(self):
        return self._table_touch_z

    def block_height_m(self):
        return self._block_height_m

    async def measure_placement(self, block_color, capture_pose, *, waypoint, expected_xy):
        """落槽测量 fake（issue #310）：闭环物理一致——块落点 = 托盘中心 + 物理偏置 + 已施加补偿。"""
        image_path = None if self._evidence_missing else self._image_path
        if self._force_failure is not None:
            measured = (
                None
                if self._force_failure == "not_detected"
                else SimpleNamespace(x=expected_xy[0] + 0.05, y=expected_xy[1], angle=0.0)
            )
            return PlacementMeasurement(
                measured=measured,
                distance_m=None if measured is None else 0.05,
                image_path=image_path,
                failure=self._force_failure,
            )
        tray_key = self._motion.places[-1][1]  # "T_RED" -> "RED"
        tray_x, tray_y = self._board_point(*TRAY_XY[tray_key.removeprefix("T_")])
        applied_dx, applied_dy, applied_yaw = self.robot.applied if self.robot is not None else (0.0, 0.0, 0.0)
        bias_dx, bias_dy = self._block_bias
        if self._tool_bias is not None:
            if self.robot is None or self.robot.last_commanded_pose is None:
                raise AssertionError("工具朝向系物理偏置需要最终放置指令位姿")
            bias_dx, bias_dy = self._tool_bias.to_world_xy(self.robot.last_commanded_pose.quaternion)
        if block_color in self._miss_colors:
            return PlacementMeasurement(measured=None, distance_m=None, image_path=image_path, failure="not_detected")
        measured = SimpleNamespace(
            x=tray_x + bias_dx + applied_dx,
            y=tray_y + bias_dy + applied_dy,
            angle=BLOCK_ANGLE + self._exec_rotation + applied_yaw,
        )
        return PlacementMeasurement(
            measured=measured,
            distance_m=math.hypot(measured.x - expected_xy[0], measured.y - expected_xy[1]),
            image_path=image_path,
            failure=None,
        )


def _wire(service):
    """闭环接线（与生产 cli.py 同构）：robot 整体读取校正栈，vision 读取已施加补偿。"""

    def _stack(tray_key):
        snapshot = service.correction_snapshot(tray_key)
        return PlacementCorrectionStack(
            learned_yaw_deg=snapshot.learned_yaw_deg,
            board_yaw_deg=snapshot.board_yaw_deg,
            tool_push_correction=snapshot.tool_push_correction,
        )

    service._robot.stack_provider = _stack
    service._vision.robot = service._robot
    return service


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
    service = _wire(
        PlacementCompensationService(
            robot=FakeRobot(),
            camera_model_store=_camera_store(tmp_path),
            store=store,
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(image_path=image, motion=motion),
        )
    )
    return SimpleNamespace(service=service, motion=motion, store=store, camera_store=service._camera_model_store)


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
        # 轮内即学即用：块 1 把世界系 −X 2mm 反旋到朝向系；块 2 即复用同一个
        # 工具向量。yaw 单层共享（v6，ADR 0013）：块 1 全量学到 −1.4°，块 2 顶着
        # 已生效的 −1.4° 残差归零，共享估计保持 −1.4°。
        experience = view["experience"]
        assert experience["fingerprints_match"] is True
        assert math.hypot(
            experience["tool_push_mm"]["forward_mm"], experience["tool_push_mm"]["left_mm"]
        ) == pytest.approx(2.0, abs=0.1)
        assert experience["learned_yaw_deg"] == pytest.approx(-1.4, abs=1e-6)
        assert experience["yaw_sample_count"] == 2
        # 生产快照的 XY 唯一来自共享工具朝向系；yaw 为单层共享值。
        snapshot = harness.service.correction_snapshot("T_RED")
        assert snapshot.learned_yaw_deg == pytest.approx(-1.4, abs=1e-6)
        assert snapshot.board_yaw_deg == pytest.approx(0.0)
        assert snapshot.tool_push_correction.magnitude_m() == pytest.approx(0.002, abs=0.0001)

    @pytest.mark.asyncio
    async def test_sample_records_tray_angle_and_transport_rotation(self, harness):
        """样本落盘：框角（学习参考）+ 搬运旋转（诊断）双通道（issue #268）。"""
        await harness.service.start(**_start_kwargs(rounds=1))
        sample = next(s for s in harness.service._session.samples if s.status == "ok")
        assert sample.tray_angle_deg == pytest.approx(TRAY_ANGLE)
        assert sample.deviation.yaw_err_deg == pytest.approx(BLOCK_ANGLE + EXEC_ROTATION_DEG - TRAY_ANGLE)
        assert sample.deviation.transport_rotation_deg == pytest.approx(EXEC_ROTATION_DEG)

    @pytest.mark.asyncio
    async def test_pick_place_height_semantics_with_table_archive(self, tmp_path, config):
        """抓放高度全触摸链（issue #660/#661）：抓取 Z = 台面触摸 + 块高 − grip_press_m、
        放置 Z = 盘面触摸 + 块高；无存档（VM）沿用原 z 不动。"""
        vision = FakeVision(table_touch_z=0.041, block_height=0.03)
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
        motion = FakeMotion()
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        robot = FakeRobot(tracking_yaw_offset_deg=1.5)
        service = _wire(
            PlacementCompensationService(
                robot=robot,
                camera_model_store=_camera_store(tmp_path),
                store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=FakeVision(image_path=image, motion=motion),
            )
        )

        await service.start(**_start_kwargs(rounds=1))

        for sample in (s for s in service._session.samples if s.status == "ok"):
            executed_pose = RobotPose(
                **{name: getattr(sample.executed.pose, name) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}
            )
            # 执行位姿 = 命令位姿叠加注入的跟踪差（世界系左乘 Rz(1.5°)）
            commanded_q = sample.commanded.pose.quaternion
            expected_q = quaternion_multiply(rpy_to_quaternion(0.0, 0.0, math.radians(1.5)), commanded_q)
            assert quaternion_angle_deg(executed_pose.quaternion, expected_q) == pytest.approx(0.0, abs=1e-9)
            # 入账朝向必须等于实测位姿的朝向，不是命令位姿的
            assert sample.tool_push_increment.heading_deg == pytest.approx(_world_heading_deg(executed_pose), abs=1e-9)
            assert sample.yaw_chain.executed_place_yaw_deg != pytest.approx(
                sample.yaw_chain.commanded_place_yaw_deg, abs=1e-3
            )

    @pytest.mark.asyncio
    async def test_tool_push_generalizes_across_trays_positions_and_wrap90_headings(self, tmp_path, config):
        """同一工具倾斜偏差只随最终法兰朝向旋转，不随托盘键或世界位置改写。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        physical_tool_bias = ToolPushCorrection(forward_m=0.002, left_m=0.001)
        vision = FakeVision(
            image_path=image,
            motion=motion,
            block_bias=(0.0, 0.0),
            tool_bias=physical_tool_bias,
            exec_rotation=-0.5,
        )
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            )
        )

        expected_tool_correction = ToolPushCorrection(forward_m=-0.002, left_m=-0.001)
        for index, board_rotation_deg in enumerate((0.0, 44.0, 46.0, 89.0)):
            if index > 0:
                current = service.refresh_state()
                store.save_state(replace(current, board_yaw_offset_deg=board_rotation_deg))
                service.refresh_state()
            tray_angle = wrap_yaw_deviation_deg(TRAY_ANGLE + board_rotation_deg)
            vision.angle_overrides = {"RED": [tray_angle], "YELLOW": [tray_angle]}

            view = await service.start(**_start_kwargs(rounds=1))
            assert view["stage"] == CompensationStage.COMPLETE.value
            assert {sample.tray_color for sample in service._session.samples} == {"RED", "YELLOW"}
            expected_heading = _world_heading_deg(CAPTURE) + wrap_yaw_deviation_deg(board_rotation_deg)
            assert {round(sample.tool_push_increment.heading_deg, 9) for sample in service._session.samples} == {
                round(expected_heading, 9)
            }
            if index == 0:
                assert service._session.samples[0].deviation.magnitude_mm == pytest.approx(
                    physical_tool_bias.magnitude_m() * 1000.0
                )
                residual_samples = service._session.samples[1:]
            else:
                residual_samples = service._session.samples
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
        motion = FakeMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=FakeVision(image_path=image, motion=motion, exec_rotation=12.0),  # 块框 yaw 12.5°
            )
        )
        view = await service.start(**_start_kwargs(rounds=1))
        samples = [s for s in service._session.samples if s.status == "ok"]
        assert [s.yaw_status for s in samples] == ["learned"] * len(samples)
        # 首样本全量建基准（−12.5°），第二笔残差随补偿归零、学习值收敛
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(-12.5, abs=0.2)

    @pytest.mark.asyncio
    async def test_yaw_gate_applies_after_baseline_established(self, tmp_path, config):
        """基准建立后 10° 门继续生效（issue #268 伪影防护不变）：轮间出现 12° 台阶，
        该轮 yaw 全拒学、XY 照学，学习值停在既有基准。"""
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeMotion()
        store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
        vision = FakeVision(image_path=image, motion=motion, exec_rotation=-0.5)
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            )
        )
        view = await service.start(**_start_kwargs())  # 轮 1 干净建基准（残差 ~0°）
        baseline_yaw = view["experience"]["learned_yaw_deg"]
        vision._exec_rotation = 12.0  # 轮间出现 12° 台阶（伪影或真实皆先拒）
        await service.confirm_reset()
        round2 = [s for s in service._session.samples if s.round == 2 and s.status == "ok"]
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
        restarted = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=harness.camera_store,
                store=harness.store,
                config=config,
                motion=FakeMotionManager(FakeMotion()),
                is_task_busy=lambda: False,
                vision=harness.service._vision,
            )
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
        motion = FakeMotion()
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=FakeVision(image_path=image, motion=motion, block_bias=(0.0002, 0.0), exec_rotation=0.1),
            )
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
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=store,
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=FakeVision(image_path=image, motion=motion, miss_colors={"RED"}),
            )
        )
        view = await service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        assert view["sample_count"] == 2  # RED 复检失败也计入样本（failed），YELLOW 正常
        samples = service._session.samples
        failed = next(sample for sample in samples if sample.block_color == "RED")
        assert failed.status == "failed"
        assert failed.fail_code == "recheck_missed"

    @pytest.mark.asyncio
    async def test_recheck_out_of_tolerance_records_failed_sample(self, tmp_path, config):
        """落点超容差（interface 注入）：样本显式失败，经验不污染。"""
        vision = FakeVision(force_failure="out_of_tolerance")
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service._session.samples if sample.status == "failed"]
        assert len(failed) == 2
        assert all(sample.fail_code == "recheck_missed" for sample in failed)
        assert "落点偏离" in failed[0].fail_reason

    @pytest.mark.asyncio
    async def test_recheck_evidence_missing_fails_sample(self, tmp_path, config):
        """证据缺失（issue #310）：测量成功但无证据帧 → 显式失败，不静默放行。"""
        vision = FakeVision(evidence_missing=True)
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service._session.samples if sample.status == "failed"]
        assert len(failed) == 2
        assert all(sample.fail_code == "recheck_evidence_missing" for sample in failed)

    @pytest.mark.asyncio
    async def test_precheck_rejects_vm_backend(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VISION_BACKEND", "vm")
        config = AppConfig(_env_file=None)
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        motion = FakeMotion()
        service = PlacementCompensationService(
            robot=FakeRobot(),
            camera_model_store=_camera_store(tmp_path),
            store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=FakeVision(image_path=image, motion=motion),
        )
        with pytest.raises(CompensationSessionError, match="预检"):
            await service.start(**_start_kwargs())

    @pytest.mark.asyncio
    async def test_cancel_from_waiting_reset(self, harness):
        await harness.service.start(**_start_kwargs())
        view = await harness.service.cancel()
        assert view["stage"] == CompensationStage.IDLE.value
        assert harness.store.load_session_marker() is None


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
        assert snapshot.learned_yaw_deg == pytest.approx(-1.4)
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


class TestReportRendering:
    def test_report_lists_failed_and_ok_samples(self):
        samples = [
            CompensationSample(
                round=1,
                block_color="RED",
                tray_color="BLUE",
                tray_key="T_BLUE",
                mode="verify",
                status="failed",
                timestamp="2026-08-01T10:00:01",
                fail_reason="复检消歧失败",
                accepted=False,
            ),
            CompensationSample(
                round=1,
                block_color="GREEN",
                tray_color="YELLOW",
                tray_key="T_YELLOW",
                mode="verify",
                status="ok",
                timestamp="2026-08-01T10:00:02",
                deviation=PlacementDeviation(
                    dx_mm=0.2,
                    dy_mm=-0.1,
                    magnitude_mm=0.224,
                    yaw_err_deg=0.3,
                    transport_rotation_deg=0.4,
                ),
                accepted=False,
            ),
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
                CompensationSample(
                    round=1,
                    block_color="RED",
                    tray_color="BLUE",
                    tray_key="T_BLUE",
                    mode="learn",
                    status="ok",
                    timestamp="2026-08-01T10:00:00",
                    accepted=True,
                    pick_angle_deg=theta,
                    deviation=PlacementDeviation(
                        dx_mm=dx,
                        dy_mm=dy,
                        magnitude_mm=math.hypot(dx, dy),
                        yaw_err_deg=0.0,
                        transport_rotation_deg=0.0,
                    ),
                )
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
        闸①（issue #547）：触发跟随的首块整体拒学（skipped_board_follow），后续块恢复学习。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：三槽锚点建档
        vision.board_offset = (0.05, 0.03)
        view = await harness.service.confirm_reset()  # 轮 2：守卫触发 → 自动跟随续学

        assert view["stage"] == CompensationStage.COMPLETE.value
        assert [s for s in harness.service._session.samples if s.status == "failed"] == []
        round2 = [s for s in harness.service._session.samples if s.round == 2]
        assert round2[0].accepted is False
        assert round2[0].yaw_status == "skipped_board_follow"
        assert all(s.accepted is True for s in round2[1:])
        # 补偿经验的板位姿事实已更新：锚点平移到新位置，累计转角不变
        state = harness.service.refresh_state()
        assert state.board_anchor is not None
        assert state.board_anchor["T_RED"].x_m == pytest.approx(TRAY_XY["RED"][0] + 0.05, abs=0.005)
        assert state.board_anchor["T_RED"].y_m == pytest.approx(TRAY_XY["RED"][1] + 0.03, abs=0.005)
        assert state.board_yaw_offset_deg == pytest.approx(0.0, abs=1e-9)

    @pytest.mark.asyncio
    async def test_bootstrap_enables_follow_from_first_block(self, tmp_path, config):
        """开局全板建档（ADR 0013）：第一轮第一块前板被移动，锚点已足够，立即跟随续学。"""
        vision = FakeVision()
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
        assert [s for s in service._session.samples if s.status == "failed"] == []
        state = service.refresh_state()
        assert state.board_anchor is not None
        assert state.board_anchor["T_RED"].x_m == pytest.approx(TRAY_XY["RED"][0] + 0.05, abs=0.005)

    @pytest.mark.asyncio
    async def test_unreconstructable_board_fails_sample(self, tmp_path, config):
        """全板观测零特征（目标区全盲）→ 跟随裁决失败 → 样本显式失败（宁可停不猜）。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        vision.board_offset = (0.05, 0.03)
        vision.not_found = True
        await harness.service.confirm_reset()

        failed = [s for s in harness.service._session.samples if s.round == 2 and s.status == "failed"]
        assert len(failed) == 3
        assert all(s.fail_code == "tray_not_found" for s in failed)

    @pytest.mark.asyncio
    async def test_ambiguity_adjudicated_by_board_geometry_after_follow(self, tmp_path, config):
        """同色多候选（真槽 + 远处游离块）：锚点足够时跟随裁决出落在基准容差内的真槽。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1 干净建档
        vision.extra_candidates = {"RED": [(0.90, 0.90, TRAY_ANGLE)]}  # 轮 2 红槽出现游离候选
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        assert [s for s in harness.service._session.samples if s.round == 2 and s.status == "failed"] == []

    @pytest.mark.asyncio
    async def test_session_observation_uses_placed_block_centers(self, tmp_path, config):
        """会话全板观测：本轮已放块以仅中心（frame_angle=None）顶替其缺测槽位。"""
        vision = FakeVision(block_positions={"RED": (0.60, 0.10)})
        harness = _make_service(tmp_path, config, vision=vision)
        service = harness.service
        service._session.block_colors = ["RED"]
        service._session.tray_colors = ["GREEN"]
        service._session.session_placed_map = {"RED": "T_GREEN"}  # 红块坐绿槽（GREEN 不在 fake 槽位表 → 槽缺测）
        service._session.anchor_slots = {"T_GREEN": SlotObservation(x_m=0.60, y_m=0.10, frame_angle_deg=TRAY_ANGLE)}

        observed = await service._observe_board_in_session()

        assert observed["T_GREEN"].frame_angle_deg is None  # 仅中心：块角度不进观测
        assert (observed["T_GREEN"].x_m, observed["T_GREEN"].y_m) == pytest.approx((0.60, 0.10))

    @pytest.mark.asyncio
    async def test_followed_block_not_learned_and_learning_recovers(self, tmp_path, config):
        """闸①②（issue #547）：轮间整板旋转 10° → 首块位置守卫触发跟随，该块整体拒学
        （残差含锚点传播误差，不是工具误差）；基准观测优先重建后，后续块立即恢复学习。

        回归：2026-08-19 现场会话中板动后的污染残差曾照常入账，alpha 积分累积到 6.3mm。
        """
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：干净学习
        vision.board_rotation_deg = 10.0  # 轮间整板旋转（槽位移 >15mm，位置守卫触发）
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service._session.samples if s.round == 2]
        assert all(s.status == "ok" for s in round2)
        # 闸①：首块（目标是近质心的蓝槽，位置守卫无感）由框角守卫兜住，整体拒学
        assert round2[0].accepted is False
        assert round2[0].yaw_status == "skipped_frame_guard"
        # 闸②：基准观测优先重建——后续块守卫不再误报，恢复学习（学得快）
        assert all(s.accepted is True for s in round2[1:])
        # 无污染：工具推压仍在轮 1 收敛水平（2mm 物理偏置），不被几何残差拽走
        state = harness.service.refresh_state()
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.002, abs=0.001)

    @pytest.mark.asyncio
    async def test_frame_jump_follow_refuses_sample_and_rebaselines(self, tmp_path, config):
        """闸①② 框角路径（issue #547）：整板转 3°（槽位移 < 位置容差，仅框角守卫可察觉）→
        跟随成功、本块整体拒学；框角基准随观测重建，下一块守卫不再误报、恢复学习。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        vision.board_rotation_deg = 3.0  # 槽位移 ~9mm < 15mm 位置容差，但框角跳 3° > 1.5° 守卫
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service._session.samples if s.round == 2]
        assert all(s.status == "ok" for s in round2)
        assert round2[0].accepted is False
        assert round2[0].yaw_status == "skipped_frame_guard"
        assert all(s.accepted is True for s in round2[1:])

    @pytest.mark.asyncio
    async def test_large_board_rotation_current_block_uses_fresh_observation(self, tmp_path, config):
        """issue #656 回归：轮间整板旋转 70°（现场实锤场景）——跟随成功后当前块
        必须用新鲜重测的槽位（XY + 框角），不被经验 anchor 的旧板位传播值覆盖；
        落槽前 yaw 守卫：重测框角 −19.5° 被板 yaw 通道（70° wrap90 = −20°）覆盖 → 落槽；
        该块闸①整体拒学，后续块恢复。

        旧行为：anchor 被旧观测覆盖 + 放置 yaw 零修正 → 当前块按错位基准硬放
        （现场落点偏 ~18°，复检块角与框角差 40°，yaw 学习全跳）。
        """
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())  # 轮 1：干净建档
        vision.board_rotation_deg = 70.0  # 轮间大角度转板（位置守卫必然触发）
        view = await harness.service.confirm_reset()

        assert view["stage"] == CompensationStage.COMPLETE.value
        round2 = [s for s in harness.service._session.samples if s.round == 2]
        # 跟随成功后续学：无 place_yaw_mismatch 失败（板 yaw 通道接管框角）
        assert all(s.status == "ok" for s in round2), [s.fail_code for s in round2]
        # 当前块（轮 2 首块）落点 = 旋转后的真实目标槽位（旧行为曾按旧板位硬放）
        round2_places = harness.motion.places[3:]  # 轮1 三块之后
        first_target_tray = round2[0].tray_color
        expected_xy = vision._board_point(*TRAY_XY[first_target_tray])
        assert (round2_places[0][0].x, round2_places[0][0].y) == pytest.approx(expected_xy, abs=1e-9)
        assert round2[0].tray_angle_deg == pytest.approx(TRAY_ANGLE + 70.0, abs=1e-6)
        # 闸①语义不变：跟随块整体拒学，后续块恢复
        assert round2[0].accepted is False
        assert all(s.accepted is True for s in round2[1:])

    @pytest.mark.asyncio
    async def test_place_yaw_guard_fails_when_board_yaw_uncovered(self, tmp_path, config):
        """落槽前 yaw 守卫（issue #656）：跟随已尝试但板 yaw 通道仍覆盖不了重测框角时
        显式失败不硬放——90° 折叠 + 正方形双解下不猜修正量（只拒不猜）。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**self._three_color_kwargs())
        # 轮 2：板不动但槽位整体偏移 50mm（位置守卫触发跟随尝试）；观测帧帧多报框角 +20°
        # （find/multi 同口径——跟随的框角交叉验证亦见 +20° → 判几何矛盾，跟随失败，
        # 板 yaw 通道仍 0°，覆盖不了 +20° 重测框角）→ 显式失败（旧行为：按错位 yaw 硬放）
        vision.board_offset = (0.05, 0.03)
        vision.angle_overrides = {color: [TRAY_ANGLE + 20.0] for color in ("RED", "YELLOW", "BLUE")}
        await harness.service.confirm_reset()

        round2 = [s for s in harness.service._session.samples if s.round == 2]
        assert round2[0].status == "failed"
        assert round2[0].fail_code == "place_yaw_mismatch"
        # 失败的块没有发生放置（硬放被拦下）：轮1 三块 + 轮2 仅后两块
        assert len(harness.motion.places) == 3 + 2
        """闸③ 不挡真误差（issue #547）：6mm 真实物理偏置——前两条超软门拒收，
        第三条同向即范式迁移全量追上，第四条回到正常积分；最终修正 ≈6mm。"""
        vision = FakeVision(block_bias=(0.006, 0.0))
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：两条均超 3mm 软门 → 拒收
        view = await harness.service.confirm_reset()  # 轮 2：第三条触发迁移，第四条正常

        assert view["stage"] == CompensationStage.COMPLETE.value
        samples = [s for s in harness.service._session.samples if s.status == "ok"]
        assert [s.accepted for s in samples] == [False, False, True, True]
        state = harness.service.refresh_state()
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.006, abs=0.001)


# ─── issue #272：会话严格守卫 / 完成态 / 通道启停 / 闭环收敛 ───


def _make_service(tmp_path, config, *, vision=None, motion=None, robot=None, logger=None):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"fake-image")
    motion = motion or FakeMotion()
    if vision is None:
        vision = FakeVision(image_path=image, motion=motion)
    else:
        # 测试基建回填：守卫测试自建 FakeVision 时不重复传 image/motion
        vision.bind_recheck(image_path=image, motion=motion)
    service = _wire(
        PlacementCompensationService(
            robot=robot or FakeRobot(),
            camera_model_store=_camera_store(tmp_path),
            store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
            config=config,
            motion=FakeMotionManager(motion),
            is_task_busy=lambda: False,
            vision=vision,
            logger=logger,
        )
    )
    return SimpleNamespace(service=service, motion=motion, image=image)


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
        vision = FakeVision(extra_candidates={"RED": [(*TRAY_XY["YELLOW"], TRAY_ANGLE)]})
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = [sample for sample in harness.service._session.samples if sample.status == "failed"]
        assert failed == []
        red_sample = next(sample for sample in harness.service._session.samples if sample.tray_color == "RED")
        assert red_sample.status == "ok"

    @pytest.mark.asyncio
    async def test_session_placed_exclusion_resets_between_rounds(self, tmp_path, config):
        """排除集随轮清空（issue #291）：轮间人工摆回后场上无残留，上轮落点不得带入本轮。"""
        vision = FakeVision()
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        assert harness.service._session.session_placed != []
        vision.not_found = True  # 本轮目标区全盲：轮 2 不会产生任何新放置
        await harness.service.confirm_reset()
        assert harness.service._session.session_placed == []

    @pytest.mark.asyncio
    async def test_ambiguous_tray_candidates_fail_sample(self, tmp_path, config):
        """同色多候选 → 歧义即失败（残留块/异物场景），该块不放、不污染经验。"""
        vision = FakeVision(extra_candidates={"RED": [(0.9, 0.9, 1.0)]})
        harness = _make_service(tmp_path, config, vision=vision)
        view = await harness.service.start(**_start_kwargs(rounds=1))
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = next(sample for sample in harness.service._session.samples if sample.tray_color == "RED")
        assert failed.status == "failed"
        assert failed.fail_code == "tray_ambiguous"
        # 另一托盘不受影响，照常学习
        ok = next(sample for sample in harness.service._session.samples if sample.tray_color == "YELLOW")
        assert ok.status == "ok"

    @pytest.mark.asyncio
    async def test_tray_position_anomaly_fails_sample(self, tmp_path, config):
        """托盘候选位置偏离本会话首测建档超容差 → 显式失败（残留块误识别防线）。"""
        vision = FakeVision(position_overrides={"RED": [(0.40, 0.20), (0.90, 0.90)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：首测建档 (0.40, 0.20)
        view = await harness.service.confirm_reset()  # 轮 2：位置跳到 (0.90, 0.90)
        assert view["stage"] == CompensationStage.COMPLETE.value
        failed = next(
            sample for sample in harness.service._session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert failed.status == "failed"
        assert failed.fail_code == "tray_position_anomaly"
        assert "偏离本会话首测" in failed.fail_reason

    @pytest.mark.asyncio
    async def test_tray_position_within_tolerance_passes(self, tmp_path, config):
        """位置在容差内（毫米级检测噪声）不触发守卫。"""
        vision = FakeVision(position_overrides={"RED": [(0.40, 0.20), (0.405, 0.204)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        await harness.service.confirm_reset()
        sample = next(
            sample for sample in harness.service._session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert sample.status == "ok"

    @pytest.mark.asyncio
    async def test_frame_angle_guard_refuses_learning_entirely(self, tmp_path, config):
        """框角跳变超阈值 → 伪影或板动（issue #547 闸①语义变更：旧"yaw 拒学、XY 照学"
        已证伪——现场数据显示框角疑似样本恰是几何污染载体）：该块 yaw/XY 整体拒学；
        伪影场景跟随裁决为恒等 M，基准重建回原值，其他块照常学习。"""
        vision = FakeVision(angle_overrides={"RED": [TRAY_ANGLE, TRAY_ANGLE + 3.0]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())  # 轮 1：框角基准 0.5°，yaw 正常学
        await harness.service.confirm_reset()  # 轮 2：RED 框角跳到 3.5°（伪影）
        sample = next(
            sample for sample in harness.service._session.samples if sample.round == 2 and sample.tray_color == "RED"
        )
        assert sample.status == "ok"
        assert sample.accepted is False
        assert sample.yaw_status == "skipped_frame_guard"
        # 闭环动力学（issue #272 + v6 单层）：轮 1 共享 yaw 收敛到 −1.4°；
        # 守卫挡住伪影样本（两通道都不入账），经验保持轮 1 收敛水平
        state = harness.service.refresh_state()
        assert state.estimator.yaw_deg == pytest.approx(-1.4, abs=1e-6)
        assert state.tool_push_estimator.correction.magnitude_m() == pytest.approx(0.002, abs=0.001)

    @pytest.mark.asyncio
    async def test_guard_bases_reset_between_sessions(self, tmp_path, config):
        """守卫基准是会话级的：新会话重新建档（托盘允许在会话间被人工移动）。"""
        vision = FakeVision(position_overrides={"RED": [(0.40, 0.20), (0.90, 0.90)]})
        harness = _make_service(tmp_path, config, vision=vision)
        await harness.service.start(**_start_kwargs())
        await harness.service.confirm_reset()  # 轮 2 触发位置守卫失败
        await harness.service.dismiss()
        # 新会话（托盘回正常位置）：首测重新建档，不再报上个会话的位置差异
        harness2 = _make_service(tmp_path, config)
        await harness2.service.start(**_start_kwargs(rounds=1))
        sample = next(sample for sample in harness2.service._session.samples if sample.tray_color == "RED")
        assert sample.status == "ok"


class TestCompletionFlow:
    """完成态出口 + 页内报告 + 续学（issue #272）。"""

    @pytest.mark.asyncio
    async def test_zero_sample_round_exposed_and_warned(self, tmp_path, config):
        """整轮 0 有效样本（目标区托盘未就位场景）→ last_round 暴露 + 不静默（issue #277）。"""
        vision = FakeVision(not_found=True)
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
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(-1.4, abs=0.3)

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
        assert snapshot.learned_yaw_deg == pytest.approx(-1.4)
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
            mean_correction=SimpleNamespace(translation=(0.001, -0.002, 0.0), angle_deg=0.5),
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
        # ΔT_mean 换算：米 → 毫米逐位保持
        assert view["delta_t_mean"] == {"translation_mm": [1.0, -2.0, 0.0], "angle_deg": 0.5}
        assert view["experience"] == {
            "fingerprints_match": True,
            "xy_active": True,
            "yaw_active": True,
            "learned_yaw_deg": 0.0,
            "yaw_sample_count": 0,
            "tool_push_mm": {"forward_mm": 0.0, "left_mm": 0.0},
        }

    def test_mean_correction_absent_leaves_delta_null(self):
        view = build_session_view(
            CompensationSession(),
            state=ExperienceState.empty(),
            fingerprints={},
            report=None,
            verdict_history=[],
        )
        assert view["delta_t_mean"] is None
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
        motion = FakeMotion()
        image = tmp_path / "capture.jpg"
        image.write_bytes(b"fake-image")
        # 物理偏置：XY (1.2, -0.8)mm；yaw = 1.0 + (-2.5) - 0.5 = -2.0°
        vision = FakeVision(image_path=image, motion=motion, block_bias=(0.0012, -0.0008), exec_rotation=-2.5)
        service = _wire(
            PlacementCompensationService(
                robot=FakeRobot(),
                camera_model_store=_camera_store(tmp_path),
                store=PlacementCompensationStore(calibration_root=tmp_path / "calib"),
                config=config,
                motion=FakeMotionManager(motion),
                is_task_busy=lambda: False,
                vision=vision,
            )
        )

        await service.start(**_start_kwargs(rounds=6))
        for _ in range(5):
            view = await service.confirm_reset()
        assert view["stage"] == CompensationStage.COMPLETE.value

        # 轮 1 首块（零经验）：残差 = 物理偏置本身
        first = next(s for s in service._session.samples if s.status == "ok")
        assert first.deviation.yaw_err_deg == pytest.approx(-2.0, abs=1e-6)
        assert first.deviation.magnitude_mm == pytest.approx(math.hypot(1.2, -0.8), abs=1e-6)

        # 逐轮最大残差有界（方向反转 bug 此处逐轮翻倍：2→4→8）
        for round_index in range(1, 7):
            samples = [s for s in service._session.samples if s.round == round_index and s.status == "ok"]
            assert max(abs(s.deviation.yaw_err_deg) for s in samples) <= 2.0 + 1e-6
        # 末轮收敛（静差 bug 此处停在 1°）
        final = [s for s in service._session.samples if s.round == 6 and s.status == "ok"]
        assert len(final) == 2
        for sample in final:
            assert abs(sample.deviation.yaw_err_deg) < 0.5
            assert sample.deviation.magnitude_mm < 0.5
        # 经验收敛到物理偏置的负值（应施加的修正量）
        assert view["experience"]["learned_yaw_deg"] == pytest.approx(2.0, abs=0.3)
