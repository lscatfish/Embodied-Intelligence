# SPDX-License-Identifier: Apache-2.0
"""agent step 级共享测试工具（issue #429 装配接线锁配套）。

窄依赖真对象装配单点：生产深模块（AssemblyStepExecutor / BoardPoseFollower /
VisualSearcher）直接用真实构造签名组装；记录型替身只伪造 I/O，不重写业务算法；
StepEnv 只承载测试数据与装配，不复刻 AgentContext。

注意：本模块命名为 step_testkit 而非 conftest，避免被根目录 tests/conftest.py
遮蔽（pytest 会把 tests/ 与 tests/agent/ 同时插进 sys.path）。

数据符号（点位名/位姿/fake 子点位）见 testkit_data（issue #575 首批），
本模块只做替身与装配，不各自手写默认数据。

issue #682 起，会话级 fake 家族一并收敛至此（行为分叉保留、类名加域前缀）：
- 补偿会话四件套 FakeCompensation*（自 test_compensation_session.py 迁入，
  场景常量 CAPTURE/TRAY_XY 等随迁）；
- 放置校正会话四件套 FakePlacement*（自 test_placement_session.py 迁入，
  场景位姿用 PLACEMENT_ 前缀——与 testkit_data 的 SOURCE_POSE/TARGET_POSE 值不同）；
- FakeRobotService（自 test_motion_flows.py 迁入；其 FakeLogger 与既有
  LogRecorder 同签名同留痕形状，统一复用 LogRecorder）。

#697 期 2 起，orchestrator 级共享件自 test_agent_flow 迁入：
- MockAI（AI 客户端 fake，意图/场景/装配解析预设返回）；
- drive_orchestrator（run() 后台任务 + FakeSpeechClient.emit_* 事件链驱动）。
"""

from __future__ import annotations

import asyncio
import math
import sys
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

# speech 目录入 sys.path（speech_testkit 符号；issue #682 语音替身收敛处）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
# 本目录入 sys.path（孤立被 import 时自足，camera_model_testkit 同款先例，issue #695）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from speech_testkit import FakeSpeechClient
from testkit_data import (
    AWAY_POSE,
    HOME,
    SOURCE_SUBS,
    TARGET_SUBS,
    WAYPOINT_SOURCE_OBS,
    fake_waypoint_world,
    goto,
)

from embodied_agent.agent.context import CancellationGuard
from embodied_agent.agent.tasks.assembly.prior import AssemblyPositionPriorBuilder, MappingStation
from embodied_agent.agent.tasks.assembly.step import AssemblyStepExecutor
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.agent.tasks.observation_stations import AREA_MAIN_STATIONS, StationProvider, build_stations
from embodied_agent.agent.tasks.visual_search import VisualSearcher
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyResult, IntentResult, SceneResult
from embodied_agent.robot.placement.composition import PlacementCorrectionStack, compose_place_pose
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.models import BlockMeasurement, BlockObject, HeightQuality, TrayObject
from embodied_agent.vision.service import (
    PlacementMeasurement,
    assemble_pick_target,
    assemble_place_in_slot_target,
    assemble_place_on_block_target,
    select_candidates,
)
from robot_protocol.compensation_math import apply_world_compensation
from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion


class MockAI:
    """AI 客户端 fake（合法 I/O 边界替身）：意图/场景/装配解析全部走预设返回。

    自 test_agent_flow 迁入（#697 期 2：联动 L2 跨目录复用，收敛 testkit 不复制）。
    """

    model_name = "mock-model"

    def __init__(self, intent="task1", assembly_tasks=None):
        self._intent = intent
        self._assembly_tasks = assembly_tasks or []

    async def recognize_intent(self, text):
        return IntentResult(intent=self._intent, confidence=0.9, raw_text=text)

    async def analyze_scene(self, image_path):
        return SceneResult(description="桌面上有一个红色苹果", objects=["苹果"], success=True, raw="raw-scene")

    async def parse_assembly(self, image_path):
        if not self._assembly_tasks:
            return AssemblyResult(success=False, error="mock 无指令", raw="raw-empty")
        return AssemblyResult(
            tasks=self._assembly_tasks, total=len(self._assembly_tasks), success=True, raw="raw-assembly"
        )


@asynccontextmanager
async def drive_orchestrator(orchestrator):
    """驱动主控走真实事件链：起 run() 后台任务完成回调注册后，经 FakeSpeechClient.emit_* 触发。

    自 test_agent_flow 迁入（#697 期 2：联动 L2 跨目录复用）。
    """
    run_task = asyncio.create_task(orchestrator.run())
    await asyncio.sleep(0)  # 让 run() 先完成语音回调注册（注册后才会挂起常驻）
    try:
        yield
    finally:
        run_task.cancel()
        with suppress(asyncio.CancelledError):
            await run_task


class RecordingRobot:
    """记录运动序列的机械臂 mock：goto 跟踪位姿，pick/place 只留痕（不改位姿）。

    抓放后真实臂停在目标上方 hover（≠ 观察位），mock 保持 goto 位姿同样 ≠ 另一观察位，
    跳过判定结论一致。
    """

    def __init__(self, pose: RobotPose = AWAY_POSE, waypoints: dict | None = None):
        self._pose = pose
        self._waypoints = waypoints if waypoints is not None else fake_waypoint_world()
        self.calls: list[str] = []

    def waypoint_pose(self, name):
        return self._waypoints.get(name)

    async def get_pose(self):
        return self._pose

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(goto(name))  # 记录侧复用 testkit_data.goto 单一拼接实现
        pose = self._waypoints.get(name)
        if pose is None:
            raise KeyError(name)
        self._pose = pose
        return True

    async def go_home(self, speed_gear=None):
        self.calls.append("go_home")
        return True

    async def light(self, enabled):
        pass

    async def pick_at(self, target, speeds=None):
        self.calls.append("pick")
        return True

    async def place_at(self, target, speeds=None, *, tray_key=None):
        self.calls.append("place")
        return True


class FakeCompensation:
    """补偿服务 fake：记录跟随与锚点调用（只伪造 I/O，不重写业务算法）。

    任务二工作区 aggregate(issue #311)的协作接缝:commit_board_follow 的
    持久化调用与 align_at_game_start 的锚点读取都经此 fake 留痕。
    """

    def __init__(self, anchor=None):
        self._anchor = anchor
        self.follows: list = []
        self.anchor_calls: list = []

    @property
    def board_anchor(self):
        return self._anchor

    async def set_board_anchor(self, anchor, *, reason):
        self._anchor = anchor
        self.anchor_calls.append(reason)

    async def apply_board_follow(self, transform, observed_anchor):
        self.follows.append(transform)
        self._anchor = observed_anchor


class LogRecorder:
    """日志留痕替身：log 可绑定注入（窄签名 module/action/data 三参，不带 level；非 LoggerProtocol 全量），logs 供断言。"""

    def __init__(self):
        self.logs: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, data: str) -> None:
        self.logs.append((module, action, data))

    def skip_logs(self) -> list[str]:
        return [message for module, action, message in self.logs if action == "obs_skip"]


class StepEnv:
    """step 级测试装配束：真实 workspace/announcer + 注入的记录型 robot/vision。

    只承载测试数据与窄依赖组装，不复刻 AgentContext（issue #429）。
    """

    def __init__(self, robot, vision, *, gui=None, stations=None):
        self.robot = robot
        self.vision = vision
        # config 缺省 None：AssemblyStepExecutor 不施加吸取下压（生产经 ctx.config 注入）
        self.config = None
        self.compensation = FakeCompensation()
        self.log_recorder = LogRecorder()
        self.log = self.log_recorder.log  # 窄依赖注入用日志入口（LoggerProtocol 同签名）
        self.workspace = AssemblyWorkspace(self.compensation, log=self.log)
        self.speech = FakeSpeechClient()  # auto_finish=True：即发即完（原 MockSpeech 行为）
        self.announcer = Announcer(self.speech)  # 播报唯一入口（issue #340）
        self.gui = gui
        # 候选观察位（issue #1332 多目）：缺省无子站位的内存 provider
        self.stations = stations if stations is not None else make_station_provider()
        # 多目测量替身（issue #1332）：默认恒 valid；失败场景由用例替换
        self.multiview = FakeMultiview()


def make_cancel() -> CancellationGuard:
    """未被取消的守卫实例（step 级测试用）。"""
    return CancellationGuard()


def make_follower(robot, vision, workspace) -> BoardPoseFollower:
    """真实 BoardPoseFollower 窄构造装配。"""
    return BoardPoseFollower(robot=robot, vision=vision, workspace=workspace)


class _MemoryStationProvider:
    """内存 StationProvider fake：只承载子点位配置数据，主站位/派生逻辑与生产同源。"""

    def __init__(self, subs: dict[str, list[str]]):
        self._subs = subs

    def stations(self, area: str) -> list[MappingStation]:
        main = AREA_MAIN_STATIONS[area]
        return build_stations(main, self._subs.get(area, []))


def make_station_provider(subs: dict[str, list[str]] | None = None) -> StationProvider:
    """内存 StationProvider fake；缺省子点位引自 testkit_data 常量（单一事实来源）。

    只伪造 I/O（不落盘），主站位与子点位派生复用生产区定义常量（AREA_MAIN_STATIONS），
    不重写业务算法。
    """
    if subs is None:
        subs = {"source": list(SOURCE_SUBS), "target": list(TARGET_SUBS)}
    return _MemoryStationProvider(subs)


def make_searcher(
    robot, vision, workspace, log, *, retry_delay_s: float = 0.0, stations: StationProvider | None = None
) -> VisualSearcher:
    """真实 VisualSearcher 窄构造装配（测试默认重拍延时归零，单测试 <5s 纪律）。

    stations 缺省 = make_station_provider()（子点位与生产自动命名公式同构）。
    """
    return VisualSearcher(
        robot=robot,
        vision=vision,
        workspace=workspace,
        log=log,
        cancel=make_cancel(),
        stations=stations if stations is not None else make_station_provider(),
        retry_delay_s=retry_delay_s,
    )


def make_executor(
    robot, vision, workspace, log, *, cancel=None, follower=None, searcher=None, multiview=None
) -> AssemblyStepExecutor:
    """真实 AssemblyStepExecutor 窄构造装配；follower/searcher 缺省未接线（旧行为边界）。

    multiview（issue #1332）缺省 FakeMultiview()：装配步块测量恒有测量来源，
    失败场景由用例显式注入 status 非 valid 的 fake。
    """
    return AssemblyStepExecutor(
        robot=robot,
        vision=vision,
        workspace=workspace,
        log=log,
        cancel=cancel or make_cancel(),
        follower=follower,
        searcher=searcher,
        multiview=multiview if multiview is not None else FakeMultiview(),
    )


def make_prior_builder(robot, vision, workspace, log, *, cancel=None) -> AssemblyPositionPriorBuilder:
    """真实 AssemblyPositionPriorBuilder 窄构造装配。"""
    return AssemblyPositionPriorBuilder(
        robot=robot,
        vision=vision,
        workspace=workspace,
        log=log,
        cancel=cancel or make_cancel(),
    )


# ─── 会话级 fake 家族（issue #682：自 test_compensation_session / ───
# ─── test_placement_session / test_motion_flows 收敛，行为分叉保留原样）───


# 放置自动补偿校正会话场景（test_compensation_session.py 消费）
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


def world_heading_deg(pose: RobotPose) -> float:
    """从最终法兰位姿观测工具 x 轴在世界 XY 平面的朝向。"""
    axis = rotate_vector(pose.quaternion, (1.0, 0.0, 0.0))
    return math.degrees(math.atan2(axis[1], axis[0]))


class FakeCompensationRobot:
    """补偿会话 fake 机器人：I/O 由测试替身承担，放置数学调用生产纯合成。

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
        yaw_delta = (world_heading_deg(pose) - world_heading_deg(baseline) + 180.0) % 360.0 - 180.0
        self.applied = (
            pose.x - baseline.x,
            pose.y - baseline.y,
            yaw_delta,
        )
        self.last_commanded_pose = pose
        return pose


class FakeCompensationMotion:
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


class FakeCompensationMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_task2(self):
        return self._motion


class FakeMultiview:
    """多目测量 fake（issue #1332）：按颜色返回固定有效测量；status 可注入失败态。

    只伪造 I/O 边界（不模拟换位/三角化——那在生产 L1 已覆盖）；高度语义
    （顶面接触 Z/块高）由用例注入，组装公式仍走生产纯函数。
    """

    def __init__(
        self,
        *,
        status: str = "valid",
        contact_z: float = 0.06,
        height_m: float = 0.03,
        bound_image_path: str | None = None,
    ):
        self._status = status
        self._contact_z = contact_z
        self._height_m = height_m
        self._bound_image_path = bound_image_path
        self.calls: list[str] = []

    async def measure_block(self, color, *, size_mm, waypoint, stations, motion, instance_hint=None, exclude_near=()):
        from robot_protocol.colors import to_zh

        self.calls.append(to_zh(color))
        xy = instance_hint if instance_hint is not None else (0.45, -0.15)
        executable = self._status == "valid"
        return BlockMeasurement(
            instance_id="MV-fake0001",
            color=to_zh(color),
            size_mm=size_mm,
            top_contact_z_m=self._contact_z if executable else None,
            top_world_z_m=None,
            height_m=self._height_m if executable else None,
            bound_frame_id="F-fake0001" if executable else None,
            quality=HeightQuality(
                status=self._status, frame_count=2 if executable else 0, failure_count=0 if executable else 3
            ),
            xy_m=xy if executable else None,
            angle_deg=BLOCK_ANGLE if executable else None,
            capture_pose=CAPTURE if executable else None,
            bound_image_path=self._bound_image_path if executable else None,
        )


class VmHeightSeam:
    """VM 后端语义的高度 seam（issue #637）：无存档（None）→ 抓放目标组装原 z 不动。

    VM 形态的 vision fake 混入本类获得 table_plane_touch_z / block_height_m /
    build_pick_target / build_place_target 四个高度接口；组装委托生产纯函数
    （公式单点在 embodied_agent.vision.service，本类零复制）。
    """

    def table_plane_touch_z(self):
        # VM 后端无台面存档（#590）：多目链路在 capture_block_frame 前置已拒绝
        return None

    def build_pick_target(self, measurement, *, press_m):
        return assemble_pick_target(measurement, press_m=press_m)

    def build_place_in_slot_target(self, tray, carried):
        return assemble_place_in_slot_target(tray, carried)

    def build_place_on_block_target(self, support, carried):
        return assemble_place_on_block_target(support, carried)


class FakeCompensationVision:
    """补偿会话 fake 视觉（单 adapter，issue #310）：find_tray_detailed 与生产同形 + 落槽测量。

    守卫测试旋钮（issue #272）：
    - extra_candidates: color → [(x, y, angle)]，注入同色额外候选（歧义场景）；
    - position_overrides: color → [(x, y), ...]，该托盘逐次检出的位置序列（末值保持）；
    - angle_overrides: color → [angle, ...]，该托盘逐次检出的框角序列（末值保持）；
    - not_found: True 时目标区全盲（托盘未就位场景，issue #277）。
    复检旋钮（原 FakeBackend 物理闭环）：block_bias 世界系物理偏置 / tool_bias 工具朝向系
    物理偏置 / exec_rotation 执行旋转 / miss_colors 复检漏检；块落点 = 托盘中心 +
    物理偏置 + 已施加补偿（块随法兰刚性跟随）。exec_rotation 为公开属性，会话中途可变
    （轮间 yaw 台阶场景，issue #1122），其余复检旋钮仅构造注入。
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
        self.exec_rotation = exec_rotation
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

    def board_point(self, x: float, y: float) -> tuple[float, float]:
        """整板刚体运动：绕 constellation 质心旋转后再平移（物理一致）。

        公开几何 helper：测试构造「当前板位下的槽位落点」期望时使用（issue #1122）。
        """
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
        x, y = self.board_point(x, y)
        angle = self._next(self.angle_overrides, color)
        if angle is None:
            angle = self._board_angle()
        tray = TrayObject(x=x, y=y, z=0.06, angle=angle, capture_pose=CAPTURE, color=color)
        objs = [tray]
        for extra_x, extra_y, extra_angle in self.extra_candidates.get(color, []):
            extra_x, extra_y = self.board_point(extra_x, extra_y)
            objs.append(
                TrayObject(
                    x=extra_x,
                    y=extra_y,
                    z=0.06,
                    angle=extra_angle,
                    capture_pose=CAPTURE,
                    color=color,
                )
            )
        # 排除/选择算法与生产共用同一纯函数（issue #1114，tests/AGENTS.md 纪律 4）——
        # fake 不复制就近排除规则，阈值漂移与规则漂移都随生产单点
        return select_candidates(objs, exclude_near=exclude_near)

    async def detect_trays_multi(self, colors, capture_pose, *, waypoint):
        """全板观测 fake：返回各槽 先验 + board_offset（整板平移物理一致）。"""
        if self.not_found:
            return {color: [] for color in colors}
        result = {}
        for color in colors:
            if color not in TRAY_XY:
                continue
            x, y = self.board_point(*TRAY_XY[color])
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

    def build_pick_target(self, measurement, *, press_m):
        """高度组装复用生产单点（issue #637 → #1332）：逐实例测量入参，公式在生产纯函数。"""
        return assemble_pick_target(measurement, press_m=press_m)

    def build_place_in_slot_target(self, tray, carried):
        return assemble_place_in_slot_target(tray, carried)

    def build_place_on_block_target(self, support, carried):
        return assemble_place_on_block_target(support, carried)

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
        tray_x, tray_y = self.board_point(*TRAY_XY[tray_key.removeprefix("T_")])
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
            angle=BLOCK_ANGLE + self.exec_rotation + applied_yaw,
        )
        return PlacementMeasurement(
            measured=measured,
            distance_m=math.hypot(measured.x - expected_xy[0], measured.y - expected_xy[1]),
            image_path=image_path,
            failure=None,
        )


# 手动放置校正会话场景（test_placement_session.py 消费）。
# 注意：与 testkit_data 的 SOURCE_POSE/TARGET_POSE（step 级装配场景）值不同，
# 用 PLACEMENT_ 域前缀避免遮蔽（issue #682）。
PLACEMENT_SOURCE_POSE = RobotPose(x=0.30, y=0.10, z=0.25)
PLACEMENT_TARGET_POSE = RobotPose(x=0.50, y=-0.05, z=0.25)
# 托盘理论放置位姿（compute_raw_place_target 的 fake 输出）
PLACEMENT_RAW_PLACE = RobotPose(x=0.50, y=-0.05, z=0.06)


class FakePlacementRobot:
    """放置校正会话状态驱动 fake：jog 经 motion 改位姿，get_pose 读回（与生产同构：真值来自机器人）。"""

    def __init__(self, *, probe_ok: bool = True):
        self.pose = PLACEMENT_SOURCE_POSE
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
        return PLACEMENT_RAW_PLACE

    async def goto_waypoint(self, name, speed_gear=None):
        self.profiles.append(("goto_waypoint", speed_gear))
        self.pose = PLACEMENT_SOURCE_POSE if name == WAYPOINT_SOURCE_OBS else PLACEMENT_TARGET_POSE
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


class FakePlacementMotion:
    """放置校正会话运动 fake：记录运动调用序列；jog_* 与 ascend/safe_ascend 同步改 robot 位姿。"""

    def __init__(self, robot: FakePlacementRobot):
        self._robot = robot
        self.calls: list[str] = []
        self.picks: list = []  # 抓取目标留痕（issue #637 教学轮 pick 高度断言用）

    async def move_to_source_observation(self):
        self.calls.append("source_obs")
        self._robot.pose = PLACEMENT_SOURCE_POSE
        return True

    async def move_to_target_observation(self):
        self.calls.append("target_obs")
        self._robot.pose = PLACEMENT_TARGET_POSE
        return True

    async def pick_block(self, target):
        self.calls.append("pick")
        self.picks.append(target)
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


class FakePlacementMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


class FakePlacementVision(VmHeightSeam):
    def __init__(
        self,
        *,
        block_found=True,
        tray_found=True,
        probe_ok=True,
        image_dir=None,
        table_touch_z=None,
        block_height=None,
    ):
        self.block_found = block_found
        self.tray_found = tray_found
        self.probe_ok = probe_ok
        self._image_dir = image_dir
        # #637 高度存档 seam：None = VM 后端无存档（build_pick_target 原 z 不动），
        # 注入值经生产 assemble_pick_target 单点组装（与 FakeCompensationVision 同款）
        self._table_touch_z = table_touch_z
        self._block_height_m = block_height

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
            BlockObject(x=0.30, y=0.10, z=0.05, angle=1.0, capture_pose=PLACEMENT_SOURCE_POSE, color=color)
            if self.block_found
            else None
        )
        return self._result(block, "block.jpg")

    async def find_tray_detailed(self, color, pose, *, waypoint, layer=None, purpose=None):
        tray = (
            TrayObject(x=0.50, y=-0.05, z=0.06, angle=0.5, capture_pose=PLACEMENT_TARGET_POSE, color=color)
            if self.tray_found
            else None
        )
        return self._result(tray, "tray.jpg")

    def table_plane_touch_z(self):
        return self._table_touch_z

    def block_height_m(self):
        return self._block_height_m

    def build_pick_target(self, block, *, press_m):
        """高度组装复用生产单点（issue #637）：本 fake 只注入存档数据，不复制公式。"""
        return assemble_pick_target(
            block, press_m=press_m, table_touch_z=self._table_touch_z, block_height_m=self._block_height_m
        )


class FakeRobotService:
    """运动动作目录测试的机械臂服务 fake：全方法只留痕调用元组（test_motion_flows 消费）。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def pick_at(self, target, speeds=None):
        self.calls.append(("pick_at", target, speeds))
        return True

    async def place_at(self, target, speeds=None, *, tray_key=None):
        self.calls.append(("place_at", target, speeds))
        return True

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(("goto_waypoint", name, speed_gear))
        return True

    async def go_home(self, speed_gear=None):
        self.calls.append(("go_home", speed_gear))
        return True

    async def move_to(self, pose, speed_gear=None):
        self.calls.append(("move_to", pose, speed_gear))
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.calls.append(("move_line_to", pose, speed_gear))
        return True

    async def move_rel(self, dx, dy, dz, speed_gear=None):
        self.calls.append(("move_rel", dx, dy, dz, speed_gear))
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear=None):
        self.calls.append(("rotate_rel", droll, dpitch, dyaw, speed_gear))
        return True

    async def reset(self, speed_gear=None):
        self.calls.append(("reset", speed_gear))
