"""agent step 级共享测试工具（issue #429 装配接线锁配套）。

窄依赖真对象装配单点：生产深模块（AssemblyStepExecutor / BoardPoseFollower /
VisualSearcher）直接用真实构造签名组装；记录型替身只伪造 I/O，不重写业务算法；
StepEnv 只承载测试数据与装配，不复刻 AgentContext。

注意：本模块命名为 step_testkit 而非 conftest，避免被根目录 tests/conftest.py
遮蔽（pytest 会把 tests/ 与 tests/agent/ 同时插进 sys.path）。

数据符号（点位名/位姿/fake 子点位）见 testkit_data（issue #575 首批），
本模块只做替身与装配，不各自手写默认数据。
"""

from __future__ import annotations

import sys
from pathlib import Path

from embodied_agent.agent.context import CancellationGuard
from embodied_agent.agent.tasks.assembly_position_prior import AssemblyPositionPriorBuilder, MappingStation
from embodied_agent.agent.tasks.assembly_step import AssemblyStepExecutor
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.agent.tasks.observation_stations import AREA_MAIN_STATIONS, StationProvider, build_stations
from embodied_agent.agent.tasks.visual_search import VisualSearcher
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.speech.announcer import Announcer
from robot_protocol.pose import RobotPose

# 本目录入 sys.path（孤立被 import 时自足，camera_model_testkit 同款先例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from testkit_data import AWAY_POSE, SOURCE_SUBS, TARGET_SUBS, fake_waypoint_world, goto  # noqa: E402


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


class MockSpeech:
    """step 级播报客户端替身：留痕 spoken（与 test_agent_flow 的 MockSpeech 不同）。"""

    def __init__(self):
        self.spoken: list[str] = []

    async def speak(self, text):
        self.spoken.append(text)

    async def wait_for_tts_done(self, timeout=30.0):
        return True


class LogRecorder:
    """日志留痕替身：log 可绑定注入（与 LoggerProtocol 同签名），logs 供断言。"""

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

    def __init__(self, robot, vision, *, gui=None):
        self.robot = robot
        self.vision = vision
        # config 缺省 None：AssemblyStepExecutor 不施加吸取下压（生产经 ctx.config 注入）
        self.config = None
        self.compensation = FakeCompensation()
        self.log_recorder = LogRecorder()
        self.log = self.log_recorder.log  # 窄依赖注入用日志入口（LoggerProtocol 同签名）
        self.workspace = AssemblyWorkspace(self.compensation, log=self.log)
        self.speech = MockSpeech()
        self.announcer = Announcer(self.speech)  # 播报唯一入口（issue #340）
        self.gui = gui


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


def make_executor(robot, vision, workspace, log, *, cancel=None, follower=None, searcher=None) -> AssemblyStepExecutor:
    """真实 AssemblyStepExecutor 窄构造装配；follower/searcher 缺省未接线（旧行为边界）。"""
    return AssemblyStepExecutor(
        robot=robot,
        vision=vision,
        workspace=workspace,
        log=log,
        cancel=cancel or make_cancel(),
        follower=follower,
        searcher=searcher,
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
