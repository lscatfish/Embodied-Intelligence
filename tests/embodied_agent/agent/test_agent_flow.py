# SPDX-License-Identifier: Apache-2.0
"""Agent 流程测试：orchestrator + 任务对象 + 服务对象（全 mock，无硬件）。

任务一 happy path 与「唤醒→ASR→意图→执行→完成」事件链已由 L2 联动测试覆盖
（#697 期 2，历史 e2e 已并入 tests/embodied_agent/e2e/test_task2_sim_chain.py）；任务二
happy path（2 块全流程）已由 L2 联动测试同口径覆盖（#697 期 3，
（e2e 面已并入 tests/embodied_agent/e2e/test_task2_sim_chain.py，引擎真值断言强于命令计数）。
本文件保留取消/异常/停止/复位等 L2 不便触发的快速失败路径与 mock 栈专属边界
（托盘占用/块缺失/托盘缺失/六块消歧累计）。MockAI 与 drive_orchestrator
随期 2 收敛至 step_testkit 共享。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, SceneRecognitionTask
from embodied_agent.agent.tasks.assembly.step import AssemblyStepExecutor
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.models import BlockObject, DetectResult, TrayObject, VisionObject
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.adapter import VmDetectAdapter
from robot_protocol.colors import ZH_TO_EN, to_en, to_zh
from robot_protocol.pose import RobotPose
from robot_protocol.speed import SpeedGear

# 复用 step_testkit 的共享 FakeCompensation（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
# speech 目录入 sys.path（speech_testkit 语音替身，issue #682 收敛）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402
from testkit_data import (  # noqa: E402
    HOME,
    SCENE_OBS,
    SOURCE_POSE,
    TARGET_POSE,
    TASK_CARD_OBS,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
)

# ─── Mock VM（供 VisionService） ───


class MockVm:
    """区域感知的 VM mock（协议 V2.0：裸颜色查询，VM 不感知区域）。

    region 由机械臂所在拍照位决定（MockRobotClient.move_joint 按目标 y 翻转），
    与真机语义一致：同一颜色查询，在物块区返回方块、在托盘区返回托盘。
    tray_covered=True 时托盘区检测返回空（模拟被方块遮挡）。遮挡按色持续：
    release 遮挡的是本次放置的托盘色（_covered_color），其他颜色托盘仍可见
    （issue #193 双帧确认要求遮挡持续 + issue #188 换序后下一步先查托盘，
    简单的"离开托盘区复位"会把下一步的不同色托盘也误遮）。
    """

    def __init__(self):
        self.tray_covered = False
        self._covered_color: str | None = None  # None = 遮挡所有色（测试直接置 flag 的旧语义）
        self._last_tray_color: str | None = None
        self.region = "block"
        self.detect_count = 0  # detect_objects 调用次数（pinning VM 后端逐色检测行为用）

    @property
    def is_connected(self):
        return True

    async def capture_task_card(self):
        return self._image_path

    async def probe(self):
        return True

    async def detect_objects(self, color):
        self.detect_count += 1
        if self.region == "block":
            return DetectResult(command=to_en(color), objects=[VisionObject(x=40.2, y=-15.3)])
        color_en = to_en(color)
        if self.tray_covered and (self._covered_color is None or color_en == self._covered_color):
            return DetectResult(command=color_en, objects=[], not_found=True)
        self._last_tray_color = color_en  # release 据此确定遮挡的是哪色托盘
        # 不同颜色托盘返回不同坐标（避免与已放置位置混淆）
        idx = list(ZH_TO_EN).index(to_zh(color)) if to_zh(color) in ZH_TO_EN else 0
        return DetectResult(
            command=color_en,
            objects=[VisionObject(x=10.5 + idx * 20.0, y=30.2)],
        )


# ─── Mock 机械臂客户端（供 RobotService） ───


class MockRobotClient:
    """位姿跟踪 mock：movej/movel 更新当前位姿，get_pose 返回真实所在（issue #188 起
    单步循环按"当前位姿 vs 观察位点位"决定是否跳过 goto，mock 必须反映运动结果）。"""

    _HOME_POSE = RobotPose(x=0.3, y=-0.2, z=0.15)  # 初始位姿 = source 拍照位

    def __init__(self, vm=None, move_delay=0.0):
        self.commands: list[str] = []
        self.movej_speeds: list[SpeedGear | str] = []
        self._vm = vm
        self._move_delay = move_delay
        self._pose = self._HOME_POSE

    @property
    def is_connected(self):
        return True

    async def _rec(self, cmd):
        self.commands.append(cmd)
        if self._move_delay:
            await asyncio.sleep(self._move_delay)
        return True

    async def probe(self):
        return True

    async def movej(self, pose, speed_gear=SpeedGear.MEDIUM):
        self.movej_speeds.append(speed_gear)
        self._pose = pose
        if self._vm is not None:
            self._vm.region = "tray" if pose.y > 0 else "block"  # 区域由机械臂所在拍照位决定
        return await self._rec("MOVEJ")

    async def movel(self, pose, speed_gear=SpeedGear.MEDIUM):
        self._pose = pose
        return await self._rec("MOVEL")

    async def move_rel(self, *a, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("MOVE_REL")

    async def rotate_rel(self, *a, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("ROTATE_REL")

    async def descend(self, d, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("DESCEND")

    async def ascend(self, d, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("ASCEND")

    async def grip(self):
        return await self._rec("GRIP")

    async def release(self):
        if self._vm is not None:
            self._vm.tray_covered = True  # 放下方块后托盘被遮挡
            self._vm._covered_color = self._vm._last_tray_color  # 遮挡按色持续（见 MockVm）
        return await self._rec("RELEASE")

    async def light_on(self):
        return await self._rec("LIGHT_ON")

    async def light_off(self):
        return await self._rec("LIGHT_OFF")

    async def get_pose(self):
        return self._pose


# ─── 上下文工厂 ───


def make_ctx(tmp_path, *, intent="task1", assembly_tasks=None, move_delay=0.0):
    image = tmp_path / "card.jpeg"
    image.write_bytes(b"\xff\xd8\xff")  # 伪 jpeg

    config = AppConfig(_env_file=None)
    config.capture_positions = 1  # 测试走单点路径
    config.speech_assets_dir = str(tmp_path)

    vm = MockVm()
    vm._image_path = str(image)
    robot_client = MockRobotClient(vm=vm, move_delay=move_delay)
    workspace = AssemblyWorkspace(FakeCompensation())

    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    # 物块区/托盘区拍照位分开（区域由拍照位决定）：源区 y<0，目标区 y>0
    waypoints.set(SCENE_OBS, SOURCE_POSE)
    waypoints.set(TASK_CARD_OBS, SOURCE_POSE)
    waypoints.set(WAYPOINT_SOURCE_OBS, SOURCE_POSE)
    waypoints.set(WAYPOINT_TARGET_OBS, TARGET_POSE)
    # 未示教守卫（issue #1027）：HOME 模板已归零占位，复位/收尾 go_home 前须示教
    waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")

    backend = VmDetectAdapter(vm, config)
    robot_service = RobotService(robot_client, waypoints, config)
    speech = FakeSpeechClient()
    ctx = AgentContext(
        config=config,
        speech=speech,
        announcer=Announcer(speech),
        vision=VisionService(vm, backend, frame_source=VmFrameSource(vm)),
        robot=robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot_service,
        ),
        ai=MockAI(intent=intent, assembly_tasks=assembly_tasks),
        workspace=workspace,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=None,
        logger=None,
    )
    return ctx, vm, robot_client


# ─── 颜色映射 ───


class TestColors:
    def test_to_en(self):
        assert to_en("红") == "RED"
        assert to_en("红色") == "RED"
        assert to_en("red") == "RED"
        assert to_en("PURPLE") == "PURPLE"

    def test_to_zh(self):
        assert to_zh("RED") == "红"
        assert to_zh("purple") == "紫"
        assert to_zh("黄") == "黄"
        assert to_zh("绿色") == "绿"


# ─── 任务一 ───


class TestSceneTask:
    @pytest.mark.asyncio
    async def test_cancel_checkpoint(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        ctx.cancel.request_cancel()
        task = SceneRecognitionTask(ctx, ctx.cancel)
        from embodied_agent.agent.context import TaskCancelledError

        with pytest.raises(TaskCancelledError):
            await task.start()


# ─── 任务二 ───


@pytest.mark.asyncio
async def test_shared_step_executor_returns_the_exact_visual_selections(tmp_path):
    """共享单步业务服务正式任务，并携带原始视觉选择结果。"""
    ctx, _, robot = make_ctx(tmp_path)
    executor = AssemblyStepExecutor(
        robot=ctx.robot,
        vision=ctx.vision,
        workspace=ctx.workspace,
        log=ctx.log,
        cancel=ctx.cancel,
    )

    result = await executor.execute(
        AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        motion=await ctx.motion.start_task2(),
    )

    assert result.failure is None
    assert result.block_selection.selected is not None
    assert result.tray_selection.selected is not None
    assert result.block_selection.selected.color == "红"
    assert result.tray_selection.selected.color == "黄"
    assert robot.commands.count("GRIP") == 1
    assert robot.commands.count("RELEASE") == 1
    assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}


class TestAssemblyTask:
    @pytest.mark.asyncio
    async def test_occupied_tray_skipped(self, tmp_path):
        """目标托盘已被占用（前面指令放过）→ 跳过，该条不发抓取命令；整卡部分完成。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="黄"),  # 黄托盘已被第一条占用
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx, ctx.cancel)
        assert await runner.start() is False  # 部分完成：仅全成功返回 True（issue #1809）
        # 只有第一条执行了抓放
        assert robot.commands.count("GRIP") == 1
        await ctx.announcer.wait_idle()
        assert any("已占用" in s for s in ctx.speech.spoken)
        assert any("部分完成" in s and "成功1步" in s and "未完成1步" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_block_missing_skipped(self, tmp_path):
        """托盘定位成功而源区找不到方块 → 播报缺失并跳过（issue #188 换序后先拍托盘）。"""

        class NoBlockVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "block":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        no_block_vm = NoBlockVm()
        no_block_vm._image_path = vm._image_path
        ctx.vision = VisionService(
            no_block_vm, VmDetectAdapter(no_block_vm, ctx.config), frame_source=VmFrameSource(no_block_vm)
        )
        robot._vm = no_block_vm  # 区域翻转同步到新 VM（替身私有属性，非生产 `._`，#685 豁免登记）
        runner = AssemblyTaskRunner(ctx, ctx.cancel)
        assert await runner.start() is False  # 零成功：仅全成功返回 True（issue #1809）
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        assert any("缺失" in s for s in ctx.speech.spoken)
        assert any("装配失败" in s and "成功0步" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_tray_missing_skipped_before_block_visit(self, tmp_path):
        """目标区找不到托盘 → 播报托盘识别失败并跳过（换序后先于方块缺失判断，issue #188）。"""

        class NoTrayVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "tray":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        no_tray_vm = NoTrayVm()
        no_tray_vm._image_path = vm._image_path
        ctx.vision = VisionService(
            no_tray_vm, VmDetectAdapter(no_tray_vm, ctx.config), frame_source=VmFrameSource(no_tray_vm)
        )
        robot._vm = no_tray_vm  # 替身私有属性，非生产 `._`，#685 豁免登记
        runner = AssemblyTaskRunner(ctx, ctx.cancel)
        assert await runner.start() is False  # 零成功：仅全成功返回 True（issue #1809）
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        assert any("托盘识别失败" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_full_six_block_assembly(self, tmp_path):
        """6 条装配指令全流程：红→黄, 绿→红, 蓝→绿, 紫→蓝, 橙→紫, 黄→橙。

        验证：
        - 6 次 GRIP + 6 次 RELEASE
        - ctx.workspace 已放置累计 6 条记录
        - 消歧正确：placed_exclusions 递增，后续 find_block/find_tray 不受干扰
        - 证据文件落盘
        """

        class SixBlockVm(MockVm):
            """托盘间距加大到 50mm（默认 20mm 恰好等于消歧阈值边界，浮点误差会误排除）。"""

            async def detect_objects(self, color):
                if self.region == "block":
                    return DetectResult(command=to_en(color), objects=[VisionObject(x=40.2, y=-15.3)])
                color_en = to_en(color)
                if self.tray_covered and (self._covered_color is None or color_en == self._covered_color):
                    return DetectResult(command=color_en, objects=[], not_found=True)
                self._last_tray_color = color_en
                idx = list(ZH_TO_EN).index(to_zh(color)) if to_zh(color) in ZH_TO_EN else 0
                return DetectResult(
                    command=color_en,
                    objects=[VisionObject(x=10.5 + idx * 50.0, y=30.2)],
                )

        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
            AssemblyTask(seq=3, block_color="蓝", target_kind="tray", target_color="绿"),
            AssemblyTask(seq=4, block_color="紫", target_kind="tray", target_color="蓝"),
            AssemblyTask(seq=5, block_color="橙", target_kind="tray", target_color="紫"),
            AssemblyTask(seq=6, block_color="黄", target_kind="tray", target_color="橙"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        # 替换为宽间距 VM，避免消歧阈值边界问题
        six_vm = SixBlockVm()
        six_vm._image_path = vm._image_path
        ctx.vision = VisionService(six_vm, VmDetectAdapter(six_vm, ctx.config), frame_source=VmFrameSource(six_vm))
        robot._vm = six_vm  # release() 时同步 tray_covered 状态（替身私有属性，非生产 `._`，#685 豁免登记）

        runner = AssemblyTaskRunner(ctx, ctx.cancel)
        assert await runner.start() is True

        # 6 轮抓放
        assert robot.commands.count("GRIP") == 6
        assert robot.commands.count("RELEASE") == 6

        # 已放置状态：6 条记录，方块色→托盘色
        assert ctx.workspace.placement_of("红") == "黄"
        assert ctx.workspace.placement_of("绿") == "红"
        assert ctx.workspace.placement_of("蓝") == "绿"
        assert ctx.workspace.placement_of("紫") == "蓝"
        assert ctx.workspace.placement_of("橙") == "紫"
        assert ctx.workspace.placement_of("黄") == "橙"
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)) == 6

        # 消歧：placed_exclusions 累计 6 个基坐标（每次放置后递增）
        assert len(ctx.workspace.placed_exclusions()) == 6

        # 总起句 + 6 条步首预告（issue #340）：恰好一句总起含"共 6 步"；
        # 分句每步恰好一次、按任务序完整覆盖 6 条指令（任务书"复述指令内容"）
        await ctx.announcer.wait_idle()
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 6 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            "第1步，把红方块放到黄托盘上。",
            "第2步，把绿方块放到红托盘上。",
            "第3步，把蓝方块放到绿托盘上。",
            "第4步，把紫方块放到蓝托盘上。",
            "第5步，把橙方块放到紫托盘上。",
            "第6步，把黄方块放到橙托盘上。",
        ]

        # 证据落盘：指令 JSON + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("assembly_") for f in evidence_files)
        assert any(f.name.startswith("report_task2_") for f in evidence_files)
        assert any(f.name.startswith("taskcard2_") for f in evidence_files)


class TestTaskRunReport:
    """任务二整卡三态与逐步状态（issue #1809）：全部/部分/零成功、依赖阻断、
    block 未接线、异常尾部与 orchestrator 完成登记。"""

    @staticmethod
    def _read_report(tmp_path) -> dict:
        import json

        reports = sorted((tmp_path / "evidence").glob("report_task2_*.json"))
        assert reports, "报告未落盘"
        return json.loads(reports[-1].read_text(encoding="utf-8"))

    @pytest.mark.asyncio
    async def test_full_success_report_and_completed_event(self, tmp_path):
        """全成功：start() 返回 True，报告 status=completed，TASK_COMPLETED 事件。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        gui = _RecordingGui()
        ctx.gui = gui
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        assert await runner.start() is True

        report = self._read_report(tmp_path)
        assert report["success"] is True
        assert report["status"] == "completed"
        assert report["card_total"] == 2
        assert report["completed"] == 2
        assert [step["status"] for step in report["steps"]] == ["completed", "completed"]
        assert any(a.kind is TaskActivityKind.TASK_COMPLETED for a in gui.activities)
        await ctx.announcer.wait_idle()
        assert any(f.endswith("task_done.wav") for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_partial_report_returns_false_and_announces(self, tmp_path):
        """部分成功：start() 返回 False，TASK_PARTIAL，播报"成功X步未完成Y步"。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="黄"),  # 被占用跳过
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        gui = _RecordingGui()
        ctx.gui = gui
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        assert await runner.start() is False

        report = self._read_report(tmp_path)
        assert report["success"] is False
        assert report["status"] == "completed_with_skips"
        assert report["completed"] == 1
        assert report["uncompleted"] == 1
        assert any(a.kind is TaskActivityKind.TASK_PARTIAL for a in gui.activities)
        await ctx.announcer.wait_idle()
        assert any("部分完成" in s and "成功1步" in s and "未完成1步" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_zero_success_report_returns_false(self, tmp_path):
        """零成功：start() 返回 False，TASK_FAILED，播报"成功0步"。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)

        class NoBlockVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "block":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        no_block_vm = NoBlockVm()
        no_block_vm._image_path = vm._image_path
        ctx.vision = VisionService(
            no_block_vm, VmDetectAdapter(no_block_vm, ctx.config), frame_source=VmFrameSource(no_block_vm)
        )
        robot._vm = no_block_vm  # 替身私有属性，非生产 `._`，#685 豁免登记
        gui = _RecordingGui()
        ctx.gui = gui
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        assert await runner.start() is False

        report = self._read_report(tmp_path)
        assert report["success"] is False
        assert report["status"] == "failed"
        assert report["completed"] == 0
        assert any(a.kind is TaskActivityKind.TASK_FAILED for a in gui.activities)
        await ctx.announcer.wait_idle()
        assert any("装配失败" in s and "成功0步" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_block_target_unsupported_fails_without_motion(self, tmp_path):
        """block 目标（承载已入槽）：VM 栈等高接线不可用，该步 failed
        （surface_backend_unavailable，工包 E 替换旧 unsupported 标记），
        不发起任何运动、不冒充成功。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="蓝", target_kind="block", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        assert await runner.start() is False  # 1 完成 + 1 接线不可用-failed = 部分完成

        report = self._read_report(tmp_path)
        assert [step["status"] for step in report["steps"]] == ["completed", "failed"]
        assert report["steps"][1]["reason"] == "surface_backend_unavailable"
        # #1844：block 目标 failed 步同样携带承载步骤序号（红入黄槽 = 第 1 步）
        assert report["steps"][1]["dependency_seq"] == 1
        assert robot.commands.count("GRIP") == 1  # 只有 tray 步发起运动

    @pytest.mark.asyncio
    async def test_block_target_blocked_when_carrier_failed(self, tmp_path):
        """同一失败源步骤对应的后续承载必 blocked：承载步未完成 → 本步 blocked 不执行。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="蓝", target_kind="block", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)

        class NoBlockVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "block":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        no_block_vm = NoBlockVm()
        no_block_vm._image_path = vm._image_path
        ctx.vision = VisionService(
            no_block_vm, VmDetectAdapter(no_block_vm, ctx.config), frame_source=VmFrameSource(no_block_vm)
        )
        robot._vm = no_block_vm  # 替身私有属性，非生产 `._`，#685 豁免登记
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        assert await runner.start() is False

        report = self._read_report(tmp_path)
        assert [step["status"] for step in report["steps"]] == ["skipped", "blocked"]
        assert report["steps"][1]["dependency_seq"] == 1
        assert "承载方块未放置" in report["steps"][1]["reason"]
        assert robot.commands.count("GRIP") == 0  # 被阻断步不发起任何运动

    @pytest.mark.asyncio
    async def test_exception_mid_run_writes_partial_report_and_raises(self, tmp_path):
        """中途异常：写已有 step 记录及未执行尾部（blocked），异常原样上抛。"""

        class BoomOnSecondBlock(MockVm):
            def __init__(self):
                super().__init__()
                self.block_detects = 0

            async def detect_objects(self, color):
                if self.region == "block":
                    self.block_detects += 1
                    if self.block_detects >= 2:
                        raise RuntimeError("模拟第二次找块故障")
                return await super().detect_objects(color)

        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
            AssemblyTask(seq=3, block_color="蓝", target_kind="tray", target_color="绿"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        boom = BoomOnSecondBlock()
        boom._image_path = vm._image_path
        ctx.vision = VisionService(boom, VmDetectAdapter(boom, ctx.config), frame_source=VmFrameSource(boom))
        robot._vm = boom  # 替身私有属性，非生产 `._`，#685 豁免登记
        runner = AssemblyTaskRunner(ctx, ctx.cancel)

        with pytest.raises(RuntimeError, match="模拟第二次找块故障"):
            await runner.start()

        report = self._read_report(tmp_path)
        # 已执行 1 步 completed；中断步（第 2 步，执行中途被打断）标 failed 注明中断，
        # 其后未执行尾部（第 3 步）blocked（评审修复 S-02）
        assert [step["status"] for step in report["steps"]] == ["completed", "failed", "blocked"]
        assert report["steps"][1]["reason"] == "任务中止，执行中断"
        assert report["steps"][2]["reason"] == "任务中止，未执行"
        assert report["success"] is False
        assert report["status"] == "completed_with_skips"

    @pytest.mark.asyncio
    async def test_orchestrator_only_marks_done_on_full_success(self, tmp_path, wait_until):
        """orchestrator 只对全成功登记 task2 完成（issue #1809）：零成功不登记。"""
        zero_ok = [AssemblyTask(seq=1, block_color="蓝", target_kind="block", target_color="红")]
        all_ok = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=zero_ok)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            # 第一轮：零成功（block 无承载 → blocked）→ 不登记 task2
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            await wait_until(lambda: orch.state is AgentState.IDLE, timeout=15.0)
            assert "task2" not in orch.completed_tasks

            # 第二轮（同一 orchestrator）：全成功 → 登记 task2（新一局清空工作区，
            # 并复位 MockVm 的托盘遮挡替身语义——恢复复位 release 会误遮全色）
            ctx.workspace.reset_game()
            robot._vm.tray_covered = False  # 替身私有属性，非生产 `._`，#685 豁免登记
            robot._vm._covered_color = None  # 替身私有属性，非生产 `._`，#685 豁免登记
            ctx.ai = MockAI(intent="task2", assembly_tasks=all_ok)
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            await wait_until(lambda: "task2" in orch.completed_tasks, timeout=15.0)
            assert "task2" in orch.completed_tasks


class _RecordingGui:
    """GUI 事件留痕替身（push_activity 只留痕，不投影）。"""

    def __init__(self):
        self.activities: list[TaskActivity] = []

    def push_activity(self, activity: TaskActivity) -> None:
        self.activities.append(activity)


# ─── 同色消歧（基坐标） ───


class TestDisambiguation:
    @pytest.mark.asyncio
    async def test_excludes_placed_position(self, tmp_path):
        """已放置位置附近的同色物体被排除（基坐标系比较）。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)

        placed_tray = TrayObject(x=0.31, y=-0.17, color="yellow", capture_pose=pose)
        block = BlockObject(x=0.34, y=-0.185, color="red", capture_pose=pose)
        ctx.workspace.record_placement(
            block.color, placed_tray.color, ctx.vision.base_position(placed_tray), confirmed=True
        )

        class TwoRedVm(MockVm):
            async def detect_objects(self, color):
                return DetectResult(
                    command="RED",
                    objects=[
                        VisionObject(x=50.0, y=50.0),  # 真红托盘（远处，相机系 mm → 绝对 0.35m）
                        VisionObject(x=10.6, y=30.1),  # 已放置的红方块（→ 绝对 0.3106m，靠近 placed）
                    ],
                )

        two_red_vm = TwoRedVm()
        ctx.vision = VisionService(
            two_red_vm, VmDetectAdapter(two_red_vm, ctx.config), frame_source=VmFrameSource(two_red_vm)
        )
        result = await ctx.vision.find_tray_detailed(
            "红", pose, waypoint=WAYPOINT_TARGET_OBS, exclude_near=list(ctx.workspace.placed_exclusions())
        )
        found = result.selected
        assert found is not None
        assert found.x == pytest.approx(0.35)  # 选中的是远处的真托盘（绝对坐标米）

    @pytest.mark.asyncio
    async def test_confirm_placed(self, tmp_path):
        """放置后复测：托盘被遮挡（检测不到）= 成功。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)
        vm.region = "tray"
        vm.tray_covered = True
        assert await ctx.vision.confirm_placed("黄", pose, waypoint=WAYPOINT_TARGET_OBS) is True
        vm.tray_covered = False
        assert await ctx.vision.confirm_placed("黄", pose, waypoint=WAYPOINT_TARGET_OBS) is False


# ─── Orchestrator ───


class TestOrchestrator:
    @pytest.mark.asyncio
    async def test_unknown_intent(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path, intent="unknown")
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("今天天气不错")
            assert any("not_clear.wav" in f for f in ctx.speech.files)
            assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_stop_cancels_running_task(self, tmp_path, wait_until):
        """执行中喊停止 → 任务取消 + 机器人复位 + 回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            assert orch.state == AgentState.EXECUTING_TASK2
            # 等任务开跑：首个运动命令落 mock 记录 = 任务正卡在 move_delay 慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await orch.handle_stop()
            assert orch.state == AgentState.IDLE
            assert any("stopped.wav" in f for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_stop_recovery_keeps_task_start_revision(self, tmp_path, wait_until):
        ctx, _vm, robot = make_ctx(tmp_path, intent="task1", move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            # 等任务开跑（首个运动命令落记录），改动配置时任务仍在执行中
            await wait_until(lambda: len(robot.commands) >= 1)

            current = ctx.motion.load_configuration()
            assignments = dict(current.assignments)
            assignments[MotionActionId.RECOVERY_AGENT_HOME.value] = "MEDIUM"
            ctx.motion.save_configuration(assignments, expected_revision=current.revision)

            await orch.handle_stop()

            assert robot.movej_speeds[-1] == "SLOW"

    @pytest.mark.asyncio
    async def test_stop_intent_during_execution(self, tmp_path, wait_until):
        """执行中 ASR"停止"走 fuzzy 快速匹配触发停止。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            # 等任务开跑：首个运动命令落记录 = 任务正卡在慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await ctx.speech.emit_asr("停止")
            assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_asr_ignored_when_idle(self, tmp_path):
        """未唤醒时的 ASR 被忽略。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_asr("启动场景识别")
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None

    @pytest.mark.asyncio
    async def test_asr_failed_logs_error_and_returns_to_idle(self, tmp_path):
        """ASR 引擎失败事件（issue #1058）：error 级日志留痕 + 从 WAITING 复位回 IDLE，不播「没听清」。

        与正常空识别（asr.final 空串 → not_clear.wav）区分：失败不触发空意图 LLM 调用与误导播报。
        """

        class _FakeLogger:
            def __init__(self):
                self.entries = []

            def log(self, module, action, data, level="info"):
                self.entries.append({"module": module, "action": action, "data": data, "level": level})

        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        fake_logger = _FakeLogger()
        ctx.logger = fake_logger
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            assert orch.state == AgentState.WAITING

            await ctx.speech.emit_asr_failed(
                {"error_code": "ASR_ENGINE_UNAVAILABLE", "message": "Qwen3ASR engine not loaded", "retryable": True}
            )

            assert orch.state == AgentState.IDLE
            # 失败不触发「没听清」空意图播报（区别于正常空识别）
            assert not any("not_clear.wav" in f for f in ctx.speech.files)
            assert any(e["action"] == "asr_failed" and e["level"] == "error" for e in fake_logger.entries)

    @pytest.mark.asyncio
    async def test_wakeup_after_all_done_starts_new_round(self, tmp_path):
        """ALL_DONE 后唤醒 = 开新一轮：完成标记与放置状态复位，转 WAITING。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        orch.state = AgentState.ALL_DONE
        orch.mark_task_done("task1")
        orch.mark_task_done("task2")
        ctx.workspace.record_placement("red", "yellow", (0.0, 0.0), confirmed=True)

        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()

            assert orch.state == AgentState.WAITING
            assert not orch.completed_tasks
            assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == set()

    @pytest.mark.asyncio
    async def test_reset_intent_full_flow(self, tmp_path):
        """WAITING 下语音"复位"：机器人复位 + 状态复位 + 播报 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="reset")
        orch = AgentOrchestrator(ctx)
        orch.mark_task_done("task1")
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("复位")

            assert "MOVEJ" in robot.commands
            assert not orch.completed_tasks
            assert orch.state == AgentState.IDLE
            assert any("已复位" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_reset_during_execution(self, tmp_path, wait_until):
        """执行中喊"重置"（fuzzy）：取消任务 + 复位回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            # 等任务开跑：首个运动命令落记录 = 任务正卡在慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await ctx.speech.emit_asr("重置")
            assert orch.state == AgentState.IDLE
            # 复位路径打断播报（issue #340）：清未播队列 + 掐在途
            assert ctx.speech.cancel_count >= 1

    @pytest.mark.asyncio
    async def test_text_reset_during_execution(self, tmp_path, wait_until):
        """执行中文字"重置"（issue #1019）：与语音复位同一收尾序列（取消任务 +
        打断播报 + 机器人复位 + 一轮状态清空），差异仅不播报（现行为锁定）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        orch.mark_task_done("task1")
        ctx.workspace.record_placement("红", "黄", (0.0, 0.0), confirmed=True)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            await wait_until(lambda: len(robot.commands) >= 1)

            await orch.handle_text_command("重置")
            assert orch.state == AgentState.IDLE
            assert not orch.completed_tasks  # 一轮完成标记清空
            assert not ctx.workspace.is_tray_occupied("黄")  # 放置状态清空
            assert ctx.speech.cancel_count >= 1  # 打断播报与语音复位同语义
            assert not any("已复位" in s for s in ctx.speech.spoken)  # 文字复位不播报

    @pytest.mark.asyncio
    async def test_task_exception_speaks_error_and_recovers(self, tmp_path):
        """任务异常路径（issue #206）：出错语音反馈 + 机器人复位 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        ctx.ai = BoomAI()
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            await orch.current_task

            assert any("任务执行出错" in s for s in ctx.speech.spoken)
            assert "MOVEJ" in robot.commands
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None

    @pytest.mark.asyncio
    async def test_task_exception_speak_failure_does_not_block_recovery(self, tmp_path):
        """出错播报本身失败不得阻塞复位（issue #206）。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        class MuteSpeech(FakeSpeechClient):
            async def speak(self, text):
                raise ConnectionError("语音服务离线")

        ctx.ai = BoomAI()
        ctx.announcer = Announcer(MuteSpeech())  # 播报唯一入口（issue #340）：替换须作用于 announcer 的客户端
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            await orch.current_task

            assert "MOVEJ" in robot.commands
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None


class TestFuzzyStopPriority:
    """停止关键词优先（review #8）："停止装配"不能被"装配"截胡。"""

    def test_stop_with_object(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("停止装配") == "stop"
        assert fuzzy_match("停止抓取") == "stop"
        assert fuzzy_match("取消任务") == "stop"
        assert fuzzy_match("别动了") == "stop"

    def test_task_keywords_still_work(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("开始装配") == "task2"
        assert fuzzy_match("场景识别") == "task1"

    def test_reset_keywords(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("复位") == "reset"
        assert fuzzy_match("重置一下") == "reset"
        assert fuzzy_match("重新开始") == "reset"  # 含"开始"但必须先命中 reset
        assert fuzzy_match("再来一轮") == "reset"
