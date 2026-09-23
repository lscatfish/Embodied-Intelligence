# SPDX-License-Identifier: Apache-2.0
"""任务二主链路 L2 联动测试（#697 期 3）：orchestrator 全栈走通
「语音事件链 → 意图 task2 → fake AI 装配指令 → 建档/逐条抓放 → 报告」。

装配：linked_rig_testkit 全栈（真实 RobotClient/VmClient ↔ 仿真双服务端 +
OpenCV 后端 + 相机模型真值 fixture）+ AgentContext（MotionManager/Task2Motion、
EvidenceStore、真实 RobotService/VisionService/Announcer 串行器）；registry 工厂
生产恒接线 board_follow/visual_search/measurement（板位姿跟随/视觉搜索/归中
双拍全部真实对象，生产代码零改动）；fake 仅 AI 与语音（MockAI/FakeSpeechClient，
合法 I/O 边界替身，tests/AGENTS.md 纪律 4）。驱动经 FakeSpeechClient.emit_wakeup/
emit_asr 走真实语音事件链（orchestrator.run() 注册回调）。

观察位实测定值（基坐标系，法兰朝下 (0,1,0,0)，z=0.4 视野半宽 ≈0.21m，
法兰 = 光心目标 − 旋转后相机安装偏移（flange_xy_for_optical_center，
mount 随 simulator.yaml 走，#1903））：
- SOURCE_AREA_OBS：光心正对蓝块（default_world 布局基系 (-0.602,-0.018)）——
  找块粗拍零偏轴保「实心正方形」检测约束（test_assembly_smoke 正对先例）；
- TARGET_AREA_OBS：光心正对托盘中心（基系 (-0.322,-0.018)）——板 ±0.1485m
  一帧覆盖；橙槽（中列）偏轴仅 0.0425m（倾角 ~6°，透视 aspect ≈0.98 远离
  0.90 阈值），故装配指令取「蓝块→橙槽」（颜色与布局自洽：六色各一块各一槽）；
- TASK_CARD_OBS：光心正对任务卡2（基系 (-0.452,-0.178)）。

断言全公开接口（tests/AGENTS.md 纪律 2），L2 只断行为与真值一致不重复锁数学：
- 事件链状态迁移：唤醒 → WAITING → EXECUTING_TASK2 → 完成回 IDLE；
- 引擎真值：目标块 BlockState.IN_SLOT + tray.slot_at 色配（color_matched=True
  等价不变量）+ workspace 已放置/占用；
- 播报行为锁：总起句/步首预告（口径同 test_agent_flow，逐字锁定）+ 启动/
  完成预合成音；
- 证据四件套：taskcard2_* / ai_raw_assembly_* / assembly_*.json /
  report_task2_*（report success/status/completed/uncompleted 与指令单一致）；
- CAPTURE 真到达仿真：image_dir 落盘新渲染图；
- 运动真值：完成后世界法兰 ≈ HOME 航点（引擎真值）。

建档预期行为（#697 任务书）：capture_positions 默认 3 走建档分支，tmp 空
colors 目录 → 建档颜色全被本地颜色档案过滤（仅已建档案色可写入）→
建档缺失不阻断正式装配。

墙钟：全流程含渲染（~430ms/帧 × 任务卡/粗拍/精拍/复检 ≈7 帧）+ 双区往返
运动（time_scale=100 压缩），预计 10~20s，超 5s 单测目标属 #697 设计文档
（风险 3）批准口径——显式 timeout 标记 + 注释说明，不破 220s 硬顶。

ALL_DONE（#697 期 3 验收口径）：注册表全部任务（task1+task2）done 集跨任务
累计覆盖才 ALL_DONE——同一轮先 task1 完成回 IDLE，再 task2 完成后
orchestrator.state is AgentState.ALL_DONE。
"""

from __future__ import annotations

import asyncio
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.speech.client.announcer import Announcer
from robot_protocol.waypoint_names import (
    HOME,
    SCENE_OBS,
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
)
from simulator.world.entities import BlockColor, BlockState

# 本目录 / agent / speech 入 sys.path（rig testkit 与 step_testkit、speech_testkit
# 符号，同 test_task1_linked_flow 跨目录复用先例；本目录插入是自足关键）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
import cv2  # noqa: E402
from linked_rig_testkit import (  # noqa: E402
    DEFAULT_BLOCK_HEIGHT,
    SOURCE_OBS_POSE,
    TABLE_TOUCH_Z,
    TARGET_OBS_POSE,
    TASK_CARD_OBS_POSE,
    start_linked_rig,
)
from render_testkit import webgl_available  # noqa: E402

# 联动 e2e 依赖真实 WebGL 出图（#752 渲染统一）：无浏览器/GPU 环境整体跳过
# （环境在线性例外，tests/AGENTS.md 已登记；真机部署机有 Edge）
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显会互相拖超时（#926 统一 render_gpu 组，与 simulator 侧 GPU 用例同组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402

# 任务二观察位定值（SOURCE_OBS_POSE/TARGET_OBS_POSE/TASK_CARD_OBS_POSE）经
# linked_rig_testkit 单点导入；法兰由光心目标经 flange_xy_for_optical_center
# 反算（mount 随 simulator.yaml，#1903），推导见本文件模块 docstring（观察位实测定值一节）

# 装配指令（1 条控时长）：蓝块 → 橙槽（异色走完整落槽复检链，颜色与
# default_world 布局自洽）
BLUE_TO_ORANGE = [AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="橙")]

# 完成条件轮询上限（秒）：单任务全流程含渲染预计 10~20s（#697 风险 3 批准
# 口径），上限给足渲染抖动与系统负载余量
_COMPLETION_TIMEOUT_S = 60.0
# 双任务轮（task1 + task2）完成轮询上限（秒）
_COMPLETION_TIMEOUT_ROUND_S = 100.0
# 法兰到位容差（米）：仿真插值终点即目标位姿，留 1mm 数值余量
_ARRIVAL_TOL_M = 1e-3

# 中等畸变档（#1880）：k1=-0.15 桶形（角部归一化半径 ~0.7 处径向位移 ~5%），量级
# 参考面板畸变调参样例（tests/simulator/test_panel_distortion.py 的 -0.15/-0.2 档）；
# k3 恒 0——生产 calibrate 畸变自标定只解 (k1,k2,p1,p2)（#670 期 1），k3≠0 会留
# 不可消除的模型残差。渲染（RenderState.distortion → WebGL GLSL）与真值模型合成
# （VirtualCamera.project）同参消费——一份模型两处实现，webgl 对拍测试锁定一致
MEDIUM_DISTORTION = (-0.15, 0.05, 0.001, -0.002, 0.0)
# 畸变自标定恢复带宽（#1880）：Nelder-Mead 对干净合成对实测恢复到 1e-4 量级，
# 带宽留数值余量（防优化路径微变）
_DISTORTION_RECOVER_TOL = 0.02
# 解算精度带宽（米，#1880）：检出中心 → 生产 transform 反解 vs 世界真值——实测
# 中等畸变下最坏 0.15mm（六色），带宽 1mm（6× 余量，锁的是畸变链路不错档：
# 渲染/模型畸变失配的量级是 5mm+）
_WORLD_ACCURACY_TOL_M = 0.001
# 放置精度带宽（米，#1880）：终位相对槽心 = 解算误差 + 引擎释放沉降（微扰源）
_PLACEMENT_TOL_M = 0.003


async def _build_stack(tmp_path, *, distortion=None):
    """装配全栈联动 rig + AgentContext/orchestrator（fake 仅 AI/语音）。

    distortion（#1880）：透传 start_linked_rig——渲染与真值模型同参畸变。
    AppConfig 仿真覆盖沿 test_e2e_assembly 口径，经 rig.config 同一对象引用
    生效（rig 的 RobotService/检测后端持同一实例）：仿真无真空物理 settle 置 0；
    z_lower_m 仿真台面 z=0；grip_press_m 吃回渲染估高早停偏差；四挡 FAST
    压缩运动墙钟（time_scale=100 之外再加一层）。
    """
    rig = await start_linked_rig(tmp_path, distortion=distortion)
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(tmp_path)

    # 航点示教：任务一拍照位 = 仿真拍照基准位姿（期 2 同款）；任务二任务卡/
    # 源区/目标区观察位 = 实测定值（推导见模块 docstring）；HOME 用默认模板
    rig.waypoints.set(SCENE_OBS, rig.capture_home)
    rig.waypoints.set(TASK_CARD_OBS, TASK_CARD_OBS_POSE)
    rig.waypoints.set(SOURCE_AREA_OBS, SOURCE_OBS_POSE)
    rig.waypoints.set(TARGET_AREA_OBS, TARGET_OBS_POSE)

    speech = FakeSpeechClient()
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=rig.vision,
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task2", assembly_tasks=BLUE_TO_ORANGE),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=None,
        logger=None,
    )
    return SimpleNamespace(
        world=rig.world,
        image_dir=rig.image_dir,
        speech=speech,
        ctx=ctx,
        orch=AgentOrchestrator(ctx),
        evidence_dir=tmp_path / "evidence",
        waypoints=rig.waypoints,
        rig=rig,
    )


async def _run_stack(ns):
    """stack 生命周期包裹（两 fixture 共用）：退出时关播报串行器与 rig。"""
    try:
        yield ns
    finally:
        await ns.ctx.announcer.close()
        await ns.rig.aclose()


@pytest_asyncio.fixture
async def stack(tmp_path):
    """零畸变全栈（现行口径）。"""
    async for ns in _run_stack(await _build_stack(tmp_path)):
        yield ns


@pytest_asyncio.fixture
async def distorted_stack(tmp_path):
    """中等畸变全栈（#1880）：渲染真畸变出图 + 真值模型含畸变自标定。"""
    async for ns in _run_stack(await _build_stack(tmp_path, distortion=MEDIUM_DISTORTION)):
        yield ns


class TestTask2VoiceChain:
    @pytest.mark.asyncio
    @pytest.mark.timeout(120)  # 全流程渲染+双区往返运动预计 10~20s（#697 批准口径）
    async def test_wakeup_asr_to_task2_done(self, stack, wait_until):
        """唤醒 → ASR 意图 task2 → 全栈装配（建档+逐条抓放+复检）→ 完成回 IDLE。"""
        orch = stack.orch
        images_before = set(stack.image_dir.glob("00_*"))

        async with drive_orchestrator(orch):
            await stack.speech.emit_wakeup()
            assert orch.state is AgentState.WAITING

            await stack.speech.emit_asr("开始装配")
            await wait_until(
                lambda: orch.state is AgentState.IDLE and any(stack.evidence_dir.glob("report_task2_*")),
                timeout=_COMPLETION_TIMEOUT_S,
            )

        # CAPTURE 真到达仿真：任务流内多次拍照（任务卡/粗拍/精拍/复检）落盘新渲染图
        assert set(stack.image_dir.glob("00_*")) - images_before

        # 引擎真值：蓝块落入橙槽且颜色匹配（color_matched=True 的等价不变量）
        blue = next(b for b in stack.world.blocks if b.color is BlockColor.BLUE)
        assert blue.state is BlockState.IN_SLOT
        assert stack.world.tray.slot_at(blue.x, blue.y) is BlockColor.ORANGE

        # 工作区已放置/占用（公开接口）
        assert stack.ctx.workspace.placement_of("蓝") == "橙"
        assert stack.ctx.workspace.is_tray_occupied("橙")

        # 播报行为锁（口径同 test_agent_flow，逐字锁定）：总起句恰好一句含步数；
        # 步首预告每步恰好一次、按任务序
        opening = [s for s in stack.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 1 步。"]
        previews = [s for s in stack.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == ["第1步，把蓝方块放到橙托盘上。"]
        assert any(f.endswith("start_task2.wav") for f in stack.speech.files)
        assert any(f.endswith("task_done.wav") for f in stack.speech.files)

        # 证据四件套
        evidence_names = {f.name for f in stack.evidence_dir.glob("*")}
        assert any(n.startswith("taskcard2_") for n in evidence_names)
        assert any(n.startswith("ai_raw_assembly_") for n in evidence_names)
        assert any(n.startswith("assembly_") for n in evidence_names)
        reports = sorted(stack.evidence_dir.glob("report_task2_*.json"))
        assert len(reports) == 1
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        assert report["success"] is True
        assert report["completed"] == 1
        assert report["uncompleted"] == 0

        # 运动真值：完成后世界法兰回到 HOME 航点（引擎真值）
        home = stack.waypoints.get(HOME)
        flange = stack.world.toolhead.flange
        assert home is not None
        assert flange.x == pytest.approx(home.x, abs=_ARRIVAL_TOL_M)
        assert flange.y == pytest.approx(home.y, abs=_ARRIVAL_TOL_M)
        assert flange.z == pytest.approx(home.z, abs=_ARRIVAL_TOL_M)


class TestAllDoneRound:
    @pytest.mark.asyncio
    @pytest.mark.timeout(180)  # 双任务全流程（task1 ~8s + task2 ~15s）+ 渲染余量
    async def test_task1_then_task2_reaches_all_done(self, stack, wait_until):
        """同一轮先 task1 完成回 IDLE，再 task2 完成 → done 集跨任务累计 → ALL_DONE。"""
        orch = stack.orch

        async with drive_orchestrator(orch):
            # 第一任务：task1 场景识别（AI 意图经公开字段切换到 task1）
            stack.ctx.ai = MockAI(intent="task1")
            await stack.speech.emit_wakeup()
            await stack.speech.emit_asr("启动场景识别")
            await wait_until(
                lambda: orch.state is AgentState.IDLE and any(stack.evidence_dir.glob("report_task1_*")),
                timeout=_COMPLETION_TIMEOUT_S,
            )
            # 单任务完成只回 IDLE：done 集未覆盖注册表全集（task1+task2）不 ALL_DONE
            assert orch.state is AgentState.IDLE

            # 第二任务：task2 装配（同一轮继续累计 done 集）
            stack.ctx.ai = MockAI(intent="task2", assembly_tasks=BLUE_TO_ORANGE)
            await stack.speech.emit_wakeup()
            assert orch.state is AgentState.WAITING
            await stack.speech.emit_asr("开始装配")
            await wait_until(
                lambda: orch.state is AgentState.ALL_DONE,
                timeout=_COMPLETION_TIMEOUT_ROUND_S,
            )

        # ALL_DONE 播报 + 双任务证据齐 + 引擎真值（装配闭环在双任务轮同样成立）
        assert any(f.endswith("all_done.wav") for f in stack.speech.files)
        assert any(stack.evidence_dir.glob("report_task1_*"))
        assert any(stack.evidence_dir.glob("report_task2_*"))
        blue = next(b for b in stack.world.blocks if b.color is BlockColor.BLUE)
        assert blue.state is BlockState.IN_SLOT
        assert stack.world.tray.slot_at(blue.x, blue.y) is BlockColor.ORANGE


class TestTask2MediumDistortion:
    """中等畸变场景（#1880）：渲染真畸变 + 真值模型含畸变自标定。

    链路各环节都是真实对象：WebGL 按五系数出图（GLSL 后处理）→ OpenCV 在畸变
    图像上找块（实心正方形约束经畸变弯折的考验）→ 生产 transform（undistortPoints
    + 单应）反解世界坐标 → 全栈抓放。两个用例分别锁「精度」（解算 vs 世界真值）
    与「抓取表现」（全流程闭环 + 终位相对槽心偏差）。
    """

    @pytest.mark.asyncio
    @pytest.mark.timeout(60)  # 单 rig 冷启 + 一帧实拍（无任务流运动）
    async def test_vision_world_accuracy_under_distortion(self, distorted_stack):
        """精度：源区实拍六色全检 → transform 反解 vs 世界真值 ≤5mm；畸变系数估回。"""
        ns = distorted_stack
        # 模型畸变自标定恢复：合成对偶（project 与渲染同一数学）下应贴近真值
        model = ns.rig.store.load().model
        k1, k2, p1, p2 = model.distortion
        assert (k1, k2) != (0.0, 0.0), "畸变场景模型应带非零畸变估计"
        assert abs(k1 - MEDIUM_DISTORTION[0]) < _DISTORTION_RECOVER_TOL, f"k1 估计 {k1:.4f}"
        assert abs(k2 - MEDIUM_DISTORTION[1]) < _DISTORTION_RECOVER_TOL, f"k2 估计 {k2:.4f}"
        assert abs(p1) < 0.01 and abs(p2) < 0.01, f"切向系数异常 ({p1:.4f}, {p2:.4f})"

        # 源区观察位实拍（真实畸变渲染）→ 生产检测 → transform vs 世界真值
        await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
        image_path = await ns.ctx.vision.capture_task_card()
        image = await asyncio.to_thread(cv2.imread, image_path)
        assert image is not None, f"无法读取渲染图: {image_path}"
        pose = await ns.rig.robot_service.get_pose()
        plane_touch_z = TABLE_TOUCH_Z + DEFAULT_BLOCK_HEIGHT  # 台面块顶接触面
        worst_m = 0.0
        for block in ns.rig.world.blocks:
            dets, _status = await asyncio.to_thread(
                ns.rig.backend.detection.detect, image, block.color.value, SOURCE_AREA_OBS
            )
            assert dets, f"{block.color.value} 在畸变图像上检出为空（实心正方形约束被畸变破坏）"
            x_mm, y_mm = model.transform(
                dets[0]["center_u"], dets[0]["center_v"], capture_pose=pose, plane_touch_z=plane_touch_z
            )
            truth = ns.rig.world.block_pose(block)
            error_m = math.hypot(x_mm / 1000.0 - truth.x, y_mm / 1000.0 - truth.y)
            worst_m = max(worst_m, error_m)
        assert worst_m <= _WORLD_ACCURACY_TOL_M, f"畸变下解算最坏误差 {worst_m * 1000:.2f}mm"

    @pytest.mark.asyncio
    @pytest.mark.timeout(120)  # 全流程渲染+双区往返运动（同 stack 用例口径）
    async def test_full_grasp_flow_under_distortion(self, distorted_stack, wait_until):
        """抓取表现：唤醒 → task2 蓝块→橙槽全栈闭环，IN_SLOT + 终位相对槽心 ≤5mm。"""
        ns = distorted_stack

        async with drive_orchestrator(ns.orch):
            await ns.speech.emit_wakeup()
            assert ns.orch.state is AgentState.WAITING

            await ns.speech.emit_asr("开始装配")
            await wait_until(
                lambda: ns.orch.state is AgentState.IDLE and any(ns.evidence_dir.glob("report_task2_*")),
                timeout=_COMPLETION_TIMEOUT_S,
            )

        # 引擎真值：蓝块落入橙槽且颜色匹配
        blue = next(b for b in ns.world.blocks if b.color is BlockColor.BLUE)
        assert blue.state is BlockState.IN_SLOT, "蓝未入槽（畸变下抓放失败）"
        assert ns.world.tray.slot_at(blue.x, blue.y) is BlockColor.ORANGE
        assert ns.ctx.workspace.placement_of("蓝") == "橙"

        # 放置精度：终位相对橙槽心（工作台局部系，Block.x/y 同系）
        center_x, center_y = ns.world.tray.slot_center(BlockColor.ORANGE)
        placement_error_m = math.hypot(blue.x - center_x, blue.y - center_y)
        assert placement_error_m <= _PLACEMENT_TOL_M, (
            f"畸变下放置偏差 {placement_error_m * 1000:.2f}mm（蓝 {blue.x:.4f},{blue.y:.4f} vs 槽心 {center_x:.4f},{center_y:.4f}）"
        )

        # 报告成功（证据链闭环）
        reports = sorted(ns.evidence_dir.glob("report_task2_*.json"))
        assert len(reports) == 1
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        assert report["success"] is True and report["completed"] == 1
