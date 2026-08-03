"""Agent 流程测试：orchestrator + 任务对象 + 服务对象（全 mock，无硬件）。"""

from __future__ import annotations

import asyncio
import json

import pytest

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, SceneRecognitionTask
from embodied_agent.agent.tasks.assembly_step import AssemblyStepExecutor
from embodied_agent.agent.tasks.color_recognition_debug import ColorRecognitionDebugSession
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, IntentResult, SceneResult
from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
from embodied_agent.config import AppConfig
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.speed import SpeedGear
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.colors import ZH_TO_EN, to_en, to_zh
from embodied_agent.vision.models import BlockObject, DetectResult, TrayObject, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.homography import HomographyModel
from embodied_agent.vision.service import VisionService, WorldState
from embodied_agent.vision.vm_adapter import VmDetectAdapter

# ─── Mock 语音 ───


class MockSpeech:
    def __init__(self):
        self.spoken: list[str] = []
        self.files: list[str] = []
        self._wakeup_cbs = []
        self._asr_cbs = []

    @property
    def is_connected(self):
        return True

    def on_wakeup(self, cb):
        self._wakeup_cbs.append(cb)

    def on_asr_result(self, cb):
        self._asr_cbs.append(cb)

    async def speak(self, text):
        self.spoken.append(text)

    async def speak_file(self, path):
        self.files.append(path)

    async def cancel_speak(self):
        self.cancelled = getattr(self, "cancelled", 0) + 1

    async def wait_for_tts_done(self, timeout=30.0):
        return True

    async def emit_wakeup(self):
        for cb in self._wakeup_cbs:
            await cb()

    async def emit_asr(self, text):
        for cb in self._asr_cbs:
            await cb(text)


# ─── Mock AI ───


class MockAI:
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
    world = WorldState()
    transform = CoordinateTransform(config)

    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    # 物块区/托盘区拍照位分开（区域由拍照位决定）：源区 y<0，目标区 y>0
    waypoints.set("scene_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("task_card_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("source_area_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("target_area_obs", RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0))

    backend = VmDetectAdapter(vm, transform)
    robot_service = RobotService(robot_client, waypoints, config, transform)
    ctx = AgentContext(
        config=config,
        speech=MockSpeech(),
        vision=VisionService(vm, backend, world),
        robot=robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot_service,
        ),
        ai=MockAI(intent=intent, assembly_tasks=assembly_tasks),
        world=world,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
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
    async def test_success_flow(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        task = SceneRecognitionTask(ctx)
        assert await task.start() is True
        # 播报了场景描述 + 预合成完成音
        assert "桌面上有一个红色苹果" in ctx.speech.spoken
        assert any("task_done.wav" in f for f in ctx.speech.files)
        # 证据落盘：任务卡原图 + AI 原始响应 + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("taskcard1_") for f in evidence_files)
        assert any(f.name.startswith("ai_raw_scene_") for f in evidence_files)
        assert any(f.name.startswith("report_task1_") for f in evidence_files)

    @pytest.mark.asyncio
    async def test_cancel_checkpoint(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        ctx.cancel.request_cancel()
        task = SceneRecognitionTask(ctx)
        from embodied_agent.agent.context import TaskCancelledError

        with pytest.raises(TaskCancelledError):
            await task.start()


# ─── 任务二 ───


@pytest.mark.asyncio
async def test_shared_step_executor_returns_the_exact_visual_selections(tmp_path):
    """共享单步业务同时服务正式任务与调试会话，并携带原始视觉选择结果。"""
    ctx, _, robot = make_ctx(tmp_path)
    executor = AssemblyStepExecutor(ctx)

    result = await executor.execute(
        AssemblyTask(seq=1, block_color="红", target_color="黄"),
        motion=await ctx.motion.start_task2(),
    )

    assert result.success is True
    assert result.block_selection.selected is not None
    assert result.tray_selection.selected is not None
    assert result.block_selection.selected.color == "红"
    assert result.tray_selection.selected.color == "黄"
    assert robot.commands.count("GRIP") == 1
    assert robot.commands.count("RELEASE") == 1
    assert ctx.world.placed == {"红": "黄"}


@pytest.mark.asyncio
async def test_color_recognition_debug_session_keeps_world_state_for_two_step_ambiguity(tmp_path):
    """第二步应排除第一步放到黄托盘上的红块，并选中真正的红托盘。"""

    class AmbiguousOpenCVBackend(OpenCVDetectBackend):
        def __init__(self, image_path, color_profiles, homography_dir):
            catalog = HomographyCatalog(homography_dir)
            model = HomographyModel.from_matrix([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
            for waypoint, purpose, anchor_z in (
                ("source_area_obs", None, 0.23),
                ("target_area_obs", "tray_floor", 0.23),
                ("target_area_obs", "tray_block_top", 0.24),
            ):
                catalog.publish(
                    LayerDraft(
                        LayerRef(LayerScope(waypoint, purpose), "default"),
                        model,
                        anchor_z=anchor_z,
                        calibration_pose=RobotPose(
                            x=0.3,
                            y=-0.2 if waypoint == "source_area_obs" else 0.4,
                            z=0.15,
                            qw=1.0,
                        ),
                    )
                )
            super().__init__(
                calibrations=catalog.inventory(),
                catalog=catalog,
                color_profiles=color_profiles,
            )
            self._test_image_path = str(image_path)
            self._calls = {}

        async def detect_with_evidence(self, color, waypoint, capture_pose, *, layer=None, purpose=None):
            color_en = to_en(color)
            key = (waypoint, color_en)
            self._calls[key] = self._calls.get(key, 0) + 1
            if waypoint == "source_area_obs":
                objects = [VisionObject(x=0.30, y=-0.10, z=0.23, angle=3.0, capture_pose=capture_pose)]
            elif color_en == "YELLOW":
                objects = (
                    [VisionObject(x=0.40, y=0.20, z=0.23, angle=4.0, capture_pose=capture_pose)]
                    if self._calls[key] == 1
                    else []
                )
            elif color_en == "RED":
                objects = (
                    [
                        VisionObject(x=0.40, y=0.20, z=0.23, angle=1.0, capture_pose=capture_pose),
                        VisionObject(x=0.52, y=0.21, z=0.23, angle=2.0, capture_pose=capture_pose),
                    ]
                    if self._calls[key] == 1
                    else []
                )
            else:
                objects = []
            detections = [
                {
                    "center_u": 100.0 + index,
                    "center_v": 200.0 + index,
                    "corners_px": [(90.0, 190.0), (110.0, 190.0), (110.0, 210.0), (90.0, 210.0)],
                }
                for index, _ in enumerate(objects)
            ]
            return OpenCVDetectionBatch(
                objects=objects,
                detections=detections,
                image_path=self._test_image_path,
                layer="default",
                color_profile="calibrated",
            )

    ctx, vm, _ = make_ctx(tmp_path)
    ctx.config.vision_backend = "opencv"
    color_dir = tmp_path / "colors"
    color_dir.mkdir()
    sample = {"ranges": [{"H": [0, 10], "S": [80, 255], "V": [80, 255]}], "area": 1000}
    for waypoint, colors in {
        "source_area_obs": ["RED", "GREEN"],
        "target_area_obs": ["YELLOW", "RED"],
    }.items():
        (color_dir / f"{waypoint}.json").write_text(
            json.dumps({"colors": {color: {"samples": [sample]} for color in colors}}),
            encoding="utf-8",
        )
    backend = AmbiguousOpenCVBackend(
        vm._image_path,
        ColorProfileStore(base_dir=color_dir),
        tmp_path / "homography",
    )
    ctx.vision = VisionService(vm, backend, ctx.world)
    session = ColorRecognitionDebugSession(ctx)

    created = await session.create(
        [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="红"),
        ],
        scene_reset_confirmed=True,
    )
    assert created["state"] == "ready"
    assert all(item["ok"] for item in created["precheck"])

    assert await session.build_next_task().start() is True
    assert session.snapshot()["state"] == "ready"
    assert await session.build_next_task().start() is True

    snapshot = session.snapshot()
    assert snapshot["state"] == "completed"
    second_candidates = snapshot["steps"][1]["result"]["tray_selection"]["candidates"]
    assert second_candidates[0]["excluded"] is True
    assert second_candidates[0]["reason"] == "near_placed_object"
    assert second_candidates[1]["selected"] is True
    assert snapshot["world_state"]["placed"] == {"红": "黄", "绿": "红"}


@pytest.mark.asyncio
async def test_color_recognition_debug_session_reset_from_ready(tmp_path):
    """issue #131：ready 态（步间等待）会话可复位——清空会话数据、回到 inactive，可重新创建。

    与 /task/abort 的中止路径（cancel()、保留快照供复盘）不同：reset 等同删除会话，
    对应 issue #131"没法删除创建的那一个对话"的诉求。
    """
    from unittest.mock import AsyncMock, MagicMock

    from embodied_agent.agent.tasks.color_recognition_debug import DebugSessionError

    ctx = MagicMock()
    ctx.config.vision_backend = "opencv"
    ctx.vision.runtime_readiness = MagicMock(
        return_value=[{"kind": "vision_backend", "ok": True, "value": "opencv", "reason": None}]
    )
    ctx.vision.probe = AsyncMock(return_value=True)
    ctx.robot.probe = AsyncMock(return_value=True)
    ctx.robot.waypoint_readiness = MagicMock(return_value=[])
    ctx.motion.start_color_debug = AsyncMock(return_value=MagicMock())

    tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]

    # 非 ready 态（inactive）不可复位
    fresh = ColorRecognitionDebugSession(ctx)
    with pytest.raises(DebugSessionError) as exc_info:
        fresh.reset()
    assert exc_info.value.reason == "session_not_ready"

    session = ColorRecognitionDebugSession(ctx)
    created = await session.create(tasks, scene_reset_confirmed=True)
    assert created["state"] == "ready"
    ctx.vision.runtime_readiness.assert_called_once_with(
        {"source_area_obs": {"RED"}, "target_area_obs": {"YELLOW"}}
    )

    session.reset()
    snapshot = session.snapshot()
    assert snapshot["state"] == "inactive"
    assert snapshot["steps"] == []  # 会话数据清空，界面不再展示旧会话
    assert snapshot["precheck"] == []
    assert snapshot["error"] is None

    # 复位后可重新创建
    recreated = await session.create(tasks, scene_reset_confirmed=True)
    assert recreated["state"] == "ready"


class TestAssemblyTask:
    @pytest.mark.asyncio
    async def test_full_flow(self, tmp_path):
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True

        # 复述播报
        assert any("装配指令" in s for s in ctx.speech.spoken)
        # 两轮抓放：GRIP/RELEASE 各 2 次
        assert robot.commands.count("GRIP") == 2
        assert robot.commands.count("RELEASE") == 2
        # 已放置状态（中文键）
        assert ctx.world.placed == {"红": "黄", "绿": "红"}
        # 证据：指令 JSON + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("assembly_") for f in evidence_files)
        assert any(f.name.startswith("report_task2_") for f in evidence_files)

    @pytest.mark.asyncio
    async def test_same_color_full_flow(self, tmp_path):
        """同色指令走完整任务二流程：正常抓放、记录占用且不误报异常。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="红")]
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)

        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True

        assert robot.commands.count("GRIP") == 1
        assert robot.commands.count("RELEASE") == 1
        assert ctx.world.placed == {"红": "红"}
        assert not any("放置异常" in text for text in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_occupied_tray_skipped(self, tmp_path):
        """目标托盘已被占用（前面指令放过）→ 跳过，该条不发抓取命令。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="黄"),  # 黄托盘已被第一条占用
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True
        # 只有第一条执行了抓放
        assert robot.commands.count("GRIP") == 1
        assert any("已占用" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_block_missing_skipped(self, tmp_path):
        """托盘定位成功而源区找不到方块 → 播报缺失并跳过（issue #188 换序后先拍托盘）。"""

        class NoBlockVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "block":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        no_block_vm = NoBlockVm()
        no_block_vm._image_path = vm._image_path
        ctx.vision = VisionService(
            no_block_vm, VmDetectAdapter(no_block_vm, CoordinateTransform(ctx.config)), ctx.world
        )
        robot._vm = no_block_vm  # 区域翻转同步到新 VM
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True
        assert "GRIP" not in robot.commands
        assert any("缺失" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_tray_missing_skipped_before_block_visit(self, tmp_path):
        """目标区找不到托盘 → 播报托盘识别失败并跳过（换序后先于方块缺失判断，issue #188）。"""

        class NoTrayVm(MockVm):
            async def detect_objects(self, color):
                if self.region == "tray":
                    return DetectResult(command=to_en(color), objects=[], not_found=True)
                return await super().detect_objects(color)

        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        no_tray_vm = NoTrayVm()
        no_tray_vm._image_path = vm._image_path
        ctx.vision = VisionService(no_tray_vm, VmDetectAdapter(no_tray_vm, CoordinateTransform(ctx.config)), ctx.world)
        robot._vm = no_tray_vm
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True
        assert "GRIP" not in robot.commands
        assert any("托盘识别失败" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_full_six_block_assembly(self, tmp_path):
        """6 条装配指令全流程：红→黄, 绿→红, 蓝→绿, 紫→蓝, 橙→紫, 黄→橙。

        验证：
        - 6 次 GRIP + 6 次 RELEASE
        - ctx.world.placed 累计 6 条记录
        - 消歧正确：placed_positions 递增，后续 find_block/find_tray 不受干扰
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
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="红"),
            AssemblyTask(seq=3, block_color="蓝", target_color="绿"),
            AssemblyTask(seq=4, block_color="紫", target_color="蓝"),
            AssemblyTask(seq=5, block_color="橙", target_color="紫"),
            AssemblyTask(seq=6, block_color="黄", target_color="橙"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        # 替换为宽间距 VM，避免消歧阈值边界问题
        six_vm = SixBlockVm()
        six_vm._image_path = vm._image_path
        ctx.vision = VisionService(six_vm, VmDetectAdapter(six_vm, CoordinateTransform(ctx.config)), ctx.world)
        robot._vm = six_vm  # release() 时同步 tray_covered 状态

        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True

        # 6 轮抓放
        assert robot.commands.count("GRIP") == 6
        assert robot.commands.count("RELEASE") == 6

        # 已放置状态：6 条记录，方块色→托盘色
        assert len(ctx.world.placed) == 6
        assert ctx.world.placed["红"] == "黄"
        assert ctx.world.placed["绿"] == "红"
        assert ctx.world.placed["蓝"] == "绿"
        assert ctx.world.placed["紫"] == "蓝"
        assert ctx.world.placed["橙"] == "紫"
        assert ctx.world.placed["黄"] == "橙"

        # 消歧：placed_positions 累计 6 个基坐标（每次放置后递增）
        assert len(ctx.world.placed_positions) == 6

        # 复述播报包含全部 6 步
        recap_msgs = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert len(recap_msgs) == 1
        assert "第6步" in recap_msgs[0]

        # 证据落盘：指令 JSON + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("assembly_") for f in evidence_files)
        assert any(f.name.startswith("report_task2_") for f in evidence_files)
        assert any(f.name.startswith("taskcard2_") for f in evidence_files)


# ─── 同色消歧（基坐标） ───


class TestDisambiguation:
    @pytest.mark.asyncio
    async def test_excludes_placed_position(self, tmp_path):
        """已放置位置附近的同色物体被排除（基坐标系比较）。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)

        placed_tray = TrayObject(x=0.31, y=-0.17, color="yellow", capture_pose=pose)
        block = BlockObject(x=0.34, y=-0.185, color="red", capture_pose=pose)
        ctx.world.mark_placed(block, placed_tray, ctx.vision.base_position(placed_tray))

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
        ctx.vision = VisionService(two_red_vm, VmDetectAdapter(two_red_vm, CoordinateTransform(ctx.config)), ctx.world)
        found = await ctx.vision.find_tray("红", pose, waypoint="target_area_obs")
        assert found is not None
        assert found.x == pytest.approx(0.35)  # 选中的是远处的真托盘（绝对坐标米）

    @pytest.mark.asyncio
    async def test_confirm_placed(self, tmp_path):
        """放置后复测：托盘被遮挡（检测不到）= 成功。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)
        vm.region = "tray"
        vm.tray_covered = True
        assert await ctx.vision.confirm_placed("黄", pose, waypoint="target_area_obs") is True
        vm.tray_covered = False
        assert await ctx.vision.confirm_placed("黄", pose, waypoint="target_area_obs") is False


# ─── Orchestrator ───


class TestOrchestrator:
    @pytest.mark.asyncio
    async def test_intent_to_task1(self, tmp_path):
        """唤醒 → ASR → 意图 task1 → 任务执行完成 → 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        assert orch.state == AgentState.WAITING
        await orch._on_asr("启动场景识别")
        assert orch._current_task is not None
        await orch._current_task
        assert orch.task1_done
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_unknown_intent(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path, intent="unknown")
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("今天天气不错")
        assert any("not_clear.wav" in f for f in ctx.speech.files)
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_stop_cancels_running_task(self, tmp_path):
        """执行中喊停止 → 任务取消 + 机器人复位 + 回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        assert orch.state == AgentState.EXECUTING_TASK2
        await asyncio.sleep(0.1)  # 任务已开跑（卡在慢速运动里）

        await orch.handle_stop()
        assert orch.state == AgentState.IDLE
        assert any("stopped.wav" in f for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_stop_recovery_keeps_task_start_revision(self, tmp_path):
        ctx, _vm, robot = make_ctx(tmp_path, intent="task1", move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("启动场景识别")
        await asyncio.sleep(0.1)

        current = ctx.motion.load_configuration()
        assignments = dict(current.assignments)
        assignments[MotionActionId.RECOVERY_AGENT_HOME.value] = "MEDIUM"
        ctx.motion.save_configuration(assignments, expected_revision=current.revision)

        await orch.handle_stop()

        assert robot.movej_speeds[-1] == "SLOW"

    @pytest.mark.asyncio
    async def test_stop_intent_during_execution(self, tmp_path):
        """执行中 ASR"停止"走 fuzzy 快速匹配触发停止。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        await asyncio.sleep(0.1)

        await orch._on_asr("停止")
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_asr_ignored_when_idle(self, tmp_path):
        """未唤醒时的 ASR 被忽略。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        await orch._on_asr("启动场景识别")
        assert orch.state == AgentState.IDLE
        assert orch._current_task is None

    @pytest.mark.asyncio
    async def test_wakeup_after_all_done_starts_new_round(self, tmp_path):
        """ALL_DONE 后唤醒 = 开新一轮：完成标记与放置状态复位，转 WAITING。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        orch.state = AgentState.ALL_DONE
        orch.task1_done = True
        orch.task2_done = True
        ctx.world.mark_placed(
            BlockObject(x=40, y=-15, color="red", capture_pose=RobotPose(x=0.3, y=-0.2, z=0.15)),
            TrayObject(x=10, y=30, color="yellow", capture_pose=RobotPose(x=0.3, y=-0.2, z=0.15)),
            (0.0, 0.0),
        )

        await orch._on_wakeup()

        assert orch.state == AgentState.WAITING
        assert orch.task1_done is False
        assert orch.task2_done is False
        assert ctx.world.placed == {}

    @pytest.mark.asyncio
    async def test_reset_intent_full_flow(self, tmp_path):
        """WAITING 下语音"复位"：机器人复位 + 状态复位 + 播报 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="reset")
        orch = AgentOrchestrator(ctx)
        orch.task1_done = True
        await orch._on_wakeup()
        await orch._on_asr("复位")

        assert "MOVEJ" in robot.commands
        assert orch.task1_done is False
        assert orch.state == AgentState.IDLE
        assert any("已复位" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_reset_during_execution(self, tmp_path):
        """执行中喊"重置"（fuzzy）：取消任务 + 复位回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        await asyncio.sleep(0.1)

        await orch._on_asr("重置")
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_task_exception_speaks_error_and_recovers(self, tmp_path):
        """任务异常路径（issue #206）：出错语音反馈 + 机器人复位 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        ctx.ai = BoomAI()
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("启动场景识别")
        await orch._current_task

        assert any("任务执行出错" in s for s in ctx.speech.spoken)
        assert "MOVEJ" in robot.commands
        assert orch.state == AgentState.IDLE
        assert orch._current_task is None

    @pytest.mark.asyncio
    async def test_task_exception_speak_failure_does_not_block_recovery(self, tmp_path):
        """出错播报本身失败不得阻塞复位（issue #206）。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        class MuteSpeech(MockSpeech):
            async def speak(self, text):
                raise ConnectionError("语音服务离线")

        ctx.ai = BoomAI()
        ctx.speech = MuteSpeech()
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("启动场景识别")
        await orch._current_task

        assert "MOVEJ" in robot.commands
        assert orch.state == AgentState.IDLE
        assert orch._current_task is None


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
