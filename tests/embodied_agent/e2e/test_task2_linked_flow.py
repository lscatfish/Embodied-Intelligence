# SPDX-License-Identifier: Apache-2.0
"""任务二主链路 L2 联动测试（#697 期 3）：orchestrator 全栈走通
「语音事件链 → 意图 task2 → fake AI 装配指令 → 建档/逐条抓放 → 报告」。

装配：linked_rig_testkit 全栈（真实 RobotClient/VmClient ↔ 仿真双服务端 +
OpenCV 后端 + 相机模型真值 fixture）+ AgentContext（MotionManager/Task2Motion、
EvidenceStore、真实 RobotService/VisionService/Announcer 串行器）；registry 工厂
生产恒接线 explorer/board_follow（观察域探索 + 板跟随触发裁决真实对象，
生产代码零改动）；fake 仅 AI/语音与观察采图（MockAI/FakeSpeechClient/
LinkedVisionProxy，
合法 I/O 边界替身，tests/AGENTS.md 纪律 4）。驱动经 FakeSpeechClient.emit_wakeup/
emit_asr 走真实语音事件链（orchestrator.run() 注册回调）。

观察位实测定值（基坐标系，法兰朝下 (0,1,0,0)，z=0.4 视野半宽 ≈0.21m，
相机安装偏移 CAMERA_DX_DEFAULT=0.10 → 法兰 X 预偏 −dx 使光心正对目标区）：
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
  report_task2_*（report success/done/skipped 与指令单一致）；
- CAPTURE 真到达仿真：image_dir 落盘新渲染图；
- 运动真值：完成后世界法兰 ≈ HOME 航点（引擎真值）。

bootstrap 预期行为（#1333 W3b v2）：explorer 无条件区域探索建立托盘基线；
当前观察阶段（旧 tray_locate 已随 #1398 退役）：bootstrap（assembly_bootstrap）/
height_catalog（开局建档与补测）/block_locate（源区定位）/carried_recheck（目标侧
携带复核）/placement_check（复检），观察采图经 LinkedVisionProxy 替身
（真采图落盘 + 仿真真值槽观测回放——OpenCV 默认颜色判据对渲染色检出不可靠，
颜色档案为空）；多目块测量/抓放/复检链路全部真实服务对象。

墙钟：全流程含渲染（~430ms/帧 × 任务卡/粗拍/精拍/复检 ≈7 帧）+ 双区往返
运动（time_scale=100 压缩），预计 10~20s，超 5s 单测目标属 #697 设计文档
（风险 3）批准口径——显式 timeout 标记 + 注释说明，不破 220s 硬顶。

ALL_DONE（#697 期 3 验收口径）：注册表全部任务（task1+task2）done 集跨任务
累计覆盖才 ALL_DONE——同一轮先 task1 完成回 IDLE，再 task2 完成后
orchestrator.state is AgentState.ALL_DONE。
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.sites import ObservationSiteStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tray_profile.models import (
    TrayConstellationProfile,
    compute_geometry_digest,
    localize_world_slots,
)
from embodied_agent.agent.tray_profile.store import TrayProfileStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.speech.client.announcer import Announcer
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    HOME,
    SCENE_OBS,
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TARGET_CARRY_OBS,
    TASK_CARD_OBS,
)
from simulator.world.entities import BlockColor, BlockState
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 本目录 / agent / speech 入 sys.path（rig testkit 与 step_testkit、speech_testkit
# 符号，同 test_task1_linked_flow 跨目录复用先例；本目录插入是自足关键）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

from embodied_agent.vision.models import ObservationSnapshot, TraySlotObservation
from embodied_agent.vision.multiview import MultiViewHeightMeasurement, TaskMotionMultiviewAdapter
from robot_protocol.workspace_keys import constellation_key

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

# 观察悬停高度（基坐标系 z，米）：视野半宽 ≈0.21m（test_assembly_smoke 同款口径）
_OBSERVE_Z = 0.4

# 自由块（ON_TABLE）可见的源区侧观察阶段（#1339 W2）：height_catalog 开局建档 /
# block_locate 单帧定位——观察位在源区，取景语义覆盖自由块；其余（托盘区侧）
# 阶段注入源区同色候选会污染 bootstrap 联合匹配（见 LinkedVisionProxy 注释）
_SOURCE_SIDE_STAGES = frozenset({"height_catalog", "block_locate"})


class LinkedVisionProxy:
    """e2e 观察采图替身（I/O 边界，#1333 W3b v2）：capture_observation 真值回放。

    采图 I/O 复用真帧源（真渲染帧落盘 image_dir，「CAPTURE 真到达仿真」断言语义
    不变）；检测侧不跑 OpenCV 颜色判据（tmp 颜色档案为空、默认判据对渲染色检出
    不可靠），槽观测 = ``world.tray.slot_centers()`` 基坐标真值 + 已落槽块中心候选
    （复检帧「块盖在槽上」形态）。其余调用全部转发真 VisionService（相机模型/
    平面存档/多目像素检测照真）——观察域 v2 的 explorer/归类/裁决链路全真跑。
    """

    def __init__(self, real, world):
        self._real = real
        self._world = world

    async def capture_observation(self, *, site, stage, capture_pose, session_id, snapshot_revision):
        image_path = await self._real.capture_task_card()
        # 坐标系：Tray.slot_centers()/Block 位姿均为工作台局部系，视觉世界观测是
        # 基坐标系——经 world.table_to_base 换算（单一实现，不复制变换公式）
        yaw_deg = math.degrees(self._world.tray.yaw)
        slots = [
            TraySlotObservation(
                slot_id=constellation_key("tray", color.name),
                color=color.name,
                center_xy_m=self._world.table_to_base(*xy),
                frame_angle_deg=yaw_deg,
                source="direct_color",
                visible=True,
                line_quality=None,
                evidence_ids=(),
            )
            for color, xy in self._world.tray.slot_centers().items()
        ]
        for block in self._world.blocks:
            if block.state is BlockState.IN_SLOT:
                slots.append(
                    TraySlotObservation(
                        slot_id=constellation_key("tray", block.color.name),
                        color=block.color.name,
                        center_xy_m=self._world.table_to_base(block.x, block.y),
                        frame_angle_deg=None,
                        source="direct_color",
                        visible=True,
                        line_quality=None,
                        evidence_ids=(),
                    )
                )
            elif block.state is BlockState.ON_TABLE and stage in _SOURCE_SIDE_STAGES:
                # 自由块（#1362 高度链路）：以世界候选形态进入观察帧——远离槽网格
                # 的九色候选经生产归类解释为独立方块（开局建档/单帧定位的实体来源）。
                # 缝键用 block 前缀（B_<COLOR>）：托盘槽色与块色同池（六色各有对应
                # 槽），复用 T_<COLOR> 会与真槽观测同键同色，污染 bootstrap 槽基线
                # （同色双候选被当槽解释）。#1339 W2 起仅源区侧阶段可见：目标区侧
                # 阶段（bootstrap/复检）注入同色双候选会击穿 bootstrap 联合匹配的
                # 唯一锚点门槛（sim 布局源/目标区仅 0.28m，几何过滤不可分，按阶段
                # 语义裁剪——生产相机在托盘观察位本不覆盖源区取景语义）
                slots.append(
                    TraySlotObservation(
                        slot_id=constellation_key("block", block.color.name),
                        color=block.color.name,
                        center_xy_m=self._world.table_to_base(block.x, block.y),
                        frame_angle_deg=None,
                        source="direct_color",
                        visible=True,
                        line_quality=None,
                        evidence_ids=(),
                    )
                )
            elif block.state is BlockState.GRIPPED:
                # 被携带块（#1338 §6 tray 路径）：目标侧照片必须确认 CARRIED_CONFIRMED
                # 才允许释放——被携带块随法兰走到目标侧，同框以世界候选形态可见
                # （engine 位姿权威，x/y 已随法兰刷新）
                slots.append(
                    TraySlotObservation(
                        slot_id=constellation_key("block", block.color.name),
                        color=block.color.name,
                        center_xy_m=self._world.table_to_base(block.x, block.y),
                        frame_angle_deg=None,
                        source="direct_color",
                        visible=True,
                        line_quality=None,
                        evidence_ids=(),
                    )
                )
        return ObservationSnapshot(
            session_id=session_id,
            snapshot_revision=snapshot_revision,
            site_id=site.site_id,
            waypoint=site.waypoint,
            stage=stage,
            image_path=image_path,
            captured_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            capture_pose=capture_pose,
            color_candidates=(),
            tray_slots=tuple(slots),
            task_card_precheck=None,
            evidence_ids=(),
        )

    def __getattr__(self, name):
        return getattr(self._real, name)


def linked_tray_profile(world) -> TrayConstellationProfile:
    """仿真世界托盘的静态构型档案（受控建档替身，#1339 W2）。

    六槽世界观测与 ``LinkedVisionProxy.capture_observation`` 同一公式
    （``world.tray.slot_centers()`` 经 ``table_to_base`` 换算 + tray yaw 为框角），
    局部构型经生产 ``localize_world_slots`` 派生——bootstrap_tray 消费的档案与
    观察帧真值天然自洽（替身只伪造建档 I/O，不复刻构型数学）。
    """
    yaw_deg = math.degrees(world.tray.yaw)
    world_slots = [
        (constellation_key("tray", color.name), *world.table_to_base(*xy), yaw_deg)
        for color, xy in world.tray.slot_centers().items()
    ]
    local = localize_world_slots(world_slots)
    return TrayConstellationProfile(
        profile_id="linked-e2e-tray-profile",
        revision=1,
        model_id="SIM_TRAY",
        slots=local,
        created_at="2026-09-04T00:00:00+00:00",
        evidence_ids=(),
        geometry_digest=compute_geometry_digest(local),
    )


def _down_pose(x: float, y: float) -> RobotPose:
    """观察位（法兰朝下工作姿态，docs/design/coordinate-system.md §1）。"""
    return RobotPose(
        x=x,
        y=y,
        z=_OBSERVE_Z,
        qw=FLANGE_DOWN_QUATERNION[0],
        qx=FLANGE_DOWN_QUATERNION[1],
        qy=FLANGE_DOWN_QUATERNION[2],
        qz=FLANGE_DOWN_QUATERNION[3],
    )


# 任务二观察位定值（法兰坐标 = 目标区基系坐标 − CAMERA_DX_DEFAULT，推导见模块
# docstring）：源区正对蓝块、目标区正对托盘中心、任务卡位正对任务卡2
SOURCE_OBS_POSE = _down_pose(-0.602 - 0.10, -0.018)
TARGET_OBS_POSE = _down_pose(-0.322 - 0.10, -0.018)
TASK_CARD_OBS_POSE = _down_pose(-0.452 - 0.10, -0.178)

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


@pytest_asyncio.fixture
async def stack(tmp_path):
    """全栈联动 rig + AgentContext/orchestrator（fake 仅 AI/语音）。

    AppConfig 仿真覆盖沿 test_e2e_assembly 口径，经 rig.config 同一对象引用
    生效（rig 的 RobotService/检测后端持同一实例）：仿真无真空物理 settle 置 0；
    z_lower_m 仿真台面 z=0；grip_press_m 吃回渲染估高早停偏差；四挡 FAST
    压缩运动墙钟（time_scale=100 之外再加一层）。
    """
    rig = await start_linked_rig(tmp_path)
    # e2e 世界裁剪为单蓝块源区（#1362 开局建档）：default_world 六块布局含
    # 机械臂可达范围外的列（红/橙/黄归中位姿 IK_FAIL），非任务块的建档测量
    # 会以运动异常炸局；本 e2e 锁任务二链路（建档→快照→抓放→复检），多块
    # 同框消歧归 agent 侧 L1 与 sim 侧世界测试
    rig.world.blocks[:] = [b for b in rig.world.blocks if b.color is BlockColor.BLUE]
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
    # 源区/目标区观察位 = 实测定值（推导见模块 docstring）；目标侧持块观察位
    # （#1398 携带观察独立位）沿目标区观察位同姿（仿真真值回放携带块 + 槽观测，
    # 该位姿可达且光心覆盖托盘）；HOME 用默认模板
    rig.waypoints.set(SCENE_OBS, rig.capture_home)
    rig.waypoints.set(TASK_CARD_OBS, TASK_CARD_OBS_POSE)
    rig.waypoints.set(SOURCE_AREA_OBS, SOURCE_OBS_POSE)
    rig.waypoints.set(TARGET_AREA_OBS, TARGET_OBS_POSE)
    rig.waypoints.set(TARGET_CARRY_OBS, TARGET_OBS_POSE)
    # 多目换位子站（issue #1332）：源区观察位横向 +150mm（光心仍对块区，视野内
    # 远基线候选位）；观察点序列 = observation_sites.json 配置（现场加站位不动代码）
    rig.waypoints.set("source_sub_1", _down_pose(SOURCE_OBS_POSE.x + 0.15, -0.018), note="源区多目补充位1")
    sites = ObservationSiteStore(str(tmp_path / "observation_sites.json"))
    sites.add_sub_site("source_main")

    speech = FakeSpeechClient()
    # 高度域组合根接线（#1364）：唯一 store/service/builder + 共享 explorer 注入
    # ctx——registry 任务工厂只消费不另建（生产 cli.py 同构，禁止各自读盘缓存）
    # 静态托盘构型档案（#1339 W2）：受控建档替身（真值局部化）注入 explorer 与
    # ctx，bootstrap_tray 消费
    workspace = AssemblyWorkspace(FakeCompensation())
    cancel = CancellationGuard()
    tray_profile_store = TrayProfileStore(tmp_path / "tray_profile")
    tray_profile_store.save(linked_tray_profile(rig.world))
    height_multiview = MultiViewHeightMeasurement(robot=rig.robot_service, vision=rig.vision)
    height_explorer = ObservationExplorer(
        robot=rig.robot_service,
        vision=LinkedVisionProxy(rig.vision, rig.world),
        workspace=workspace,
        sites=sites,
        log=lambda module, action, data: None,
        cancel=cancel,
        tray_profile_store=tray_profile_store,
    )
    height_store = ManualHeightProfileStore(tmp_path / "assembly" / "manual_block_heights.json")
    heights = BlockHeightService(height_store)
    height_builder = BlockHeightCatalogBuilder(
        explorer=height_explorer,
        multiview=height_multiview,
        heights=heights,
        vision=LinkedVisionProxy(rig.vision, rig.world),
        sites=sites,
        cancel=cancel,
        log=lambda module, action, data: None,
        multiview_motion_factory=lambda motion: TaskMotionMultiviewAdapter(motion, rig.robot_service, area="source"),
    )
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=LinkedVisionProxy(rig.vision, rig.world),
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task2", assembly_tasks=BLUE_TO_ORANGE),
        workspace=workspace,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        sites=sites,
        multiview=height_multiview,
        gui=None,
        logger=None,
        cancel=cancel,
        heights=heights,
        height_builder=height_builder,
        explorer=height_explorer,
        tray_profiles=tray_profile_store,
    )
    try:
        yield SimpleNamespace(
            world=rig.world,
            image_dir=rig.image_dir,
            speech=speech,
            ctx=ctx,
            orch=AgentOrchestrator(ctx, height_service=heights),
            evidence_dir=tmp_path / "evidence",
            waypoints=rig.waypoints,
        )
    finally:
        await ctx.announcer.close()
        await rig.aclose()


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
        assert report["done"] == 1
        assert report["skipped"] == 0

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
