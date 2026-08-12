"""拍摄路径换序（issue #188）：单步循环"先托盘后物块" + 已在观察位则跳过 goto。

换序动机：复测后臂停在 target 侧，旧序下一步长途回 source 拍照再去 target，每步多一次
target↔source 往返。新序：原地拍托盘（已在观察位跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败播报顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.tasks.assembly_step import (
    _OBS_SKIP_TOLERANCE_M,
    AssemblyStepExecutor,
    AssemblyStepFailure,
)
from embodied_agent.agent.tasks.assembly_task import AssemblyTaskRunner
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion
from embodied_agent.robot.pose import RobotPose
from embodied_agent.speech.announcer import Announcer
from embodied_agent.vision.colors import to_zh
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.service import VisionSelectionResult

SOURCE_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
TARGET_POSE = RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0)
AWAY_POSE = RobotPose(x=0.0, y=0.0, z=0.5, qw=1.0)  # 远离两个观察位（默认初始位姿）


class RecordingRobot:
    """记录运动序列的机械臂 mock：goto 跟踪位姿，pick/place 只留痕（不改位姿）。

    抓放后真实臂停在目标上方 hover（≠ 观察位），mock 保持 goto 位姿同样 ≠ 另一观察位，
    跳过判定结论一致。
    """

    def __init__(self, pose: RobotPose = AWAY_POSE, waypoints: dict | None = None):
        self._pose = pose
        self._waypoints = (
            waypoints if waypoints is not None else {"source_area_obs": SOURCE_POSE, "target_area_obs": TARGET_POSE}
        )
        self.calls: list[str] = []

    def waypoint_pose(self, name):
        return self._waypoints.get(name)

    async def get_pose(self):
        return self._pose

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(f"goto:{name}")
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


class RecordingVision:
    """记录定位顺序的视觉 mock：颜色回显查询色，可注入"找不到"场景。"""

    def __init__(self, *, block_found=True, tray_found=True, placed_ok=True):
        self._block_found = block_found
        self._tray_found = tray_found
        self._placed_ok = placed_ok
        self.calls: list[str] = []

    async def find_tray_detailed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("find_tray")
        tray = (
            TrayObject(x=0.31, y=0.43, z=0.10, angle=0.0, color=to_zh(color), capture_pose=TARGET_POSE)
            if self._tray_found
            else None
        )
        return VisionSelectionResult(selected=tray, candidates=[], selection_reason="mock")

    async def find_block_detailed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("find_block")
        block = (
            BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color=to_zh(color), capture_pose=SOURCE_POSE)
            if self._block_found
            else None
        )
        return VisionSelectionResult(selected=block, candidates=[], selection_reason="mock")

    async def confirm_placed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("confirm")
        return self._placed_ok

    def base_position(self, obj):
        return (obj.x, obj.y)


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
    def __init__(self):
        self.spoken: list[str] = []

    async def speak(self, text):
        self.spoken.append(text)

    async def wait_for_tts_done(self, timeout=30.0):
        return True


class StepCtx:
    """单步执行器的最小上下文（服务对象容器 + 日志留痕）。"""

    def __init__(self, robot, vision):
        self.robot = robot
        self.vision = vision
        self.logs: list[tuple[str, str, str]] = []
        self.compensation = FakeCompensation()
        self.workspace = AssemblyWorkspace(self.compensation, log=self.log)
        self.speech = MockSpeech()
        self.announcer = Announcer(self.speech)  # 播报唯一入口（issue #340）
        self.gui = None
        self.board_follow = None  # 板位姿跟随（issue #273/#311）；默认未接线=无触发器
        self.visual_search = None  # 反应式视觉搜索（issue #341）；默认未接线=不搜索

    def check_cancel(self):
        pass

    def log(self, module, action, message):
        self.logs.append((module, action, message))

    def skip_logs(self) -> list[str]:
        return [message for module, action, message in self.logs if action == "obs_skip"]


def make_ctx(*, robot_pose=AWAY_POSE, block_found=True, tray_found=True, placed_ok=True):
    robot = RecordingRobot(pose=robot_pose)
    vision = RecordingVision(block_found=block_found, tray_found=tray_found, placed_ok=placed_ok)
    return StepCtx(robot, vision)


def make_motion(ctx) -> Task2Motion:
    snapshot = MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )
    return Task2Motion(ctx.robot, snapshot)


class TestStepOrder:
    """换序后的单步业务顺序（issue #188）。"""

    @pytest.mark.asyncio
    async def test_tray_located_before_block(self):
        """新顺序：拍托盘 → 拍物块 → 抓 → 放 → 复测（远离观察位起始，无跳过）。"""
        ctx = make_ctx()
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.success is True
        assert ctx.robot.calls == [
            "goto:target_area_obs",
            "goto:source_area_obs",
            "pick",
            "place",
            "goto:target_area_obs",  # 复测
        ]
        assert ctx.vision.calls == ["find_tray", "find_block", "confirm"]
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}

    @pytest.mark.asyncio
    async def test_skip_target_goto_when_already_there(self):
        """臂已在 target 观察位（复测后原地）：下一步托盘拍照跳过 goto。"""
        ctx = make_ctx(robot_pose=TARGET_POSE)
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.success is True
        assert ctx.robot.calls == ["goto:source_area_obs", "pick", "place", "goto:target_area_obs"]
        assert len(ctx.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_consecutive_steps_skip_repeat_target_goto(self):
        """连续两步：第一步复测后臂在 target 侧，第二步不再长途往返 target。"""
        ctx = make_ctx()
        executor = AssemblyStepExecutor(ctx)
        motion = make_motion(ctx)

        first = await executor.execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=motion)
        assert first.success is True
        ctx.robot.calls.clear()

        second = await executor.execute(AssemblyTask(seq=2, block_color="绿", target_color="紫"), motion=motion)

        assert second.success is True
        assert ctx.robot.calls == ["goto:source_area_obs", "pick", "place", "goto:target_area_obs"]
        assert len(ctx.skip_logs()) == 1
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄", "紫"}

    @pytest.mark.asyncio
    async def test_no_skip_when_pose_outside_tolerance(self):
        """在观察位容差外（>2cm）不跳过：正常 goto。"""
        near = RobotPose(x=TARGET_POSE.x + _OBS_SKIP_TOLERANCE_M + 0.01, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == ["goto:target_area_obs"]
        assert ctx.skip_logs() == []

    @pytest.mark.asyncio
    async def test_skip_within_tolerance(self):
        """在观察位容差内（<2cm）跳过 goto。"""
        near = RobotPose(x=TARGET_POSE.x + _OBS_SKIP_TOLERANCE_M - 0.01, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == []
        assert len(ctx.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_missing_waypoint_still_falls_back_go_home(self):
        """点位未示教：跳过判定不适用，维持既有 go_home 回退。"""
        ctx = make_ctx(tray_found=False)
        ctx.robot._waypoints = {}  # 无任何点位
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert "go_home" in ctx.robot.calls


class TestFailureOrder:
    """失败播报顺序变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND（先拍托盘）。"""

    @pytest.mark.asyncio
    async def test_tray_not_found_short_circuits_before_block_visit(self):
        """托盘找不到：不去物块区、不定位方块，直接 TRAY_NOT_FOUND。"""
        ctx = make_ctx(tray_found=False, block_found=False)
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.vision.calls == ["find_tray"]  # 方块定位未发生
        assert "goto:source_area_obs" not in ctx.robot.calls
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_block_not_found_after_tray_located(self):
        """托盘找到而方块缺失：BLOCK_NOT_FOUND，托盘选择结果保留在业务结果里。"""
        ctx = make_ctx(block_found=False)
        executor = AssemblyStepExecutor(ctx)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND
        assert result.tray_selection is not None and result.tray_selection.selected is not None
        assert result.block_selection is not None and result.block_selection.selected is None
        assert ctx.vision.calls == ["find_tray", "find_block"]
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_runner_speaks_tray_failure_first(self):
        """任务层播报：两者都缺时先播"托盘识别失败"而非"方块缺失"。"""
        ctx = make_ctx(tray_found=False, block_found=False)
        runner = AssemblyTaskRunner(ctx)

        ok = await runner._execute_one(
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
        )

        assert ok is False
        await ctx.announcer.wait_idle()  # 步首预告与失败句经 Announcer 异步串行播出
        assert any("托盘识别失败" in s for s in ctx.speech.spoken)
        assert not any("方块缺失" in s for s in ctx.speech.spoken)
