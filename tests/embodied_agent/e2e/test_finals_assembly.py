# SPDX-License-Identifier: Apache-2.0
"""总决赛任务二 L2 联动测试（issue #1816 工包G，基于 #697 期 3 既有模式）。

在 test_task2_linked_flow.py（六块单步 N+0）基础上扩展总决赛九块模式的核心
场景：**4+0 动态总步数**——四步「方块 → 托盘」全成功（不固定"一条指令"），
断言整卡 report completed=4/uncompleted=0、引擎四块 IN_SLOT 与槽位色配、
播报逐条预告。

装配与测试纪律同 test_task2_linked_flow.py（真实服务对象 ↔ 仿真双服务端 +
OpenCV 后端 + 相机模型真值；fake 仅 AI/语音；断言只走公开接口；render_gpu
串行组 + webgl_gpu 标记；GPU/e2e 不进 CI，本地全量验收）。

九块世界源区约束（实测）：追加三色（青/粉/棕 28mm 顶面、等高 30mm）散摆在工作台
局部 (-0.15,±0.05)/(-0.05,0)，基系 (-0.652,±0.05)/(-0.552,-0.018)，全部落在源区
观察位 FOV（±0.21m）内；左列红/橙/黄（基系 x≈-0.702）作源块时归中法兰
x≈-0.802 超 AUBO 工作半径（0.8865m），不可作源块——故源块一律取右列
（绿/蓝/紫/青/粉/棕）。粉与紫存在 OpenCV PINK 色域互相串色（仿真紫=纯品红
H150 落入 PINK H150~179，#1421 待实测缺口）。

**单叠放 1+1（block 目标）**：蓝入黄槽 + 青叠蓝全成功（issue #1819）。该场景
此前组装到「放置成功」即停——根因非渲染噪声超门，而是 stack 序列定向 place
后未回目标区观察位就复检：放置收尾姿态相机贴近块顶（近距 FOV 收窄 + 相机与
法兰安装偏移），复检帧块出视野（not_detected）或压 FOV 边缘（中心偏差/层判别
畸变）；修回复检前回观察位（与 tray 序列同口径）后，生产默认门下各门余量充足
（中心 0.13mm / 边 RMS 0.42mm / 角差 0° / 足迹零越界）。
"""

from __future__ import annotations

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
from embodied_agent.vision.surface_geometry import (
    ObservationSurface,
    SurfaceMeasurement,
    support_footprint,
)
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    SCENE_OBS,
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
)
from simulator.world.entities import BlockColor, BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 本目录 / agent / speech 入 sys.path（rig testkit 与 step_testkit、speech_testkit 符号，
# 同 test_task2_linked_flow 跨目录复用先例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

# 联动 e2e 依赖真实 WebGL 出图（#752 渲染统一）：无浏览器/GPU 环境整体跳过
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group("render_gpu"),  # 真 GPU 出图测试同组串行（#926）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402

# 观察悬停高度（基坐标系 z，米）：视野半宽 ≈0.21m（test_assembly_smoke 同款口径）
_OBSERVE_Z = 0.4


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


# 任务二观察位定值（法兰坐标 = 目标区基系坐标 − CAMERA_DX_DEFAULT，推导见
# test_task2_linked_flow 模块 docstring；九块模式沿用——追加三色散摆全部落在
# 源区 FOV 内）
SOURCE_OBS_POSE = _down_pose(-0.602 - 0.10, -0.018)
TARGET_OBS_POSE = _down_pose(-0.322 - 0.10, -0.018)
TASK_CARD_OBS_POSE = _down_pose(-0.452 - 0.10, -0.178)

# 4+0 动态总步数指令（四步入槽，异色走完整落槽复检链；颜色与 default_world
# 布局自洽：四源块（蓝/绿/紫/青）都落在源区观察位 FOV 且归中在工作半径内——
# 左列红/橙/黄归中法兰 x=−0.80 超 AUBO 工作半径（0.8865m）不可作源块；四目标槽
# （橙/蓝/绿/黄）在目标区观察位 FOV 内且含一块内侧槽（黄，实测红槽边缘槽在
# 三槽已占用后检测不可靠），槽互不重复）
ASSEMBLY_4_0 = [
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=3, block_color="紫", target_kind="tray", target_color="绿"),
    AssemblyTask(seq=4, block_color="青", target_kind="tray", target_color="黄"),
]

# 单叠放 1+1 指令（issue #1819）：蓝入黄槽 + 青叠蓝。叠放步 target_color 是承载
# 方块色（蓝，已入槽底层块）；依赖解析要求承载步先行（seq=1 是 seq=2 的承载）。
# 青作叠放源块：粉↔紫 HSV 串色（#1458）下粉不可作叠放源块；青 28mm 顶面走本色
# 规格层判别。蓝入黄槽与 4+0 同口径（黄为内侧槽，检测可靠）。
ASSEMBLY_1_1 = [
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="青", target_kind="block", target_color="蓝"),
]

# 完成条件轮询上限（秒）：四步全流程含渲染预计 60~120s（单步 ~15s × 4 + 建档），
# 上限给足渲染抖动与系统负载余量（硬顶 220s，pyproject timeout）
_COMPLETION_TIMEOUT_S = 200.0


class _RecordingLogger:
    """记录型 logger（AgentContext.logger 注入，诊断任务异常路径——orchestrator
    捕获异常后经 ctx.log 留痕，缺省 logger=None 静默丢弃）。"""

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.entries.append((module, action, data))


async def _make_stack(tmp_path: Path, nine_blocks: bool) -> SimpleNamespace:
    """全栈联动 rig + AgentContext/orchestrator（fake 仅 AI/语音）。

    配置覆盖与观察位示教同 test_task2_linked_flow.py stack fixture（AppConfig
    仿真覆盖经 rig.config 同一对象引用生效）。
    """
    rig = await start_linked_rig(tmp_path, nine_blocks=nine_blocks)
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(tmp_path)

    rig.waypoints.set(SCENE_OBS, rig.capture_home)
    rig.waypoints.set(TASK_CARD_OBS, TASK_CARD_OBS_POSE)
    rig.waypoints.set(SOURCE_AREA_OBS, SOURCE_OBS_POSE)
    rig.waypoints.set(TARGET_AREA_OBS, TARGET_OBS_POSE)

    speech = FakeSpeechClient()
    logger = _RecordingLogger()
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
        ai=MockAI(intent="task2", assembly_tasks=[]),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=None,
        logger=logger,
    )
    try:
        yield SimpleNamespace(
            world=rig.world,
            image_dir=rig.image_dir,
            speech=speech,
            ctx=ctx,
            orch=AgentOrchestrator(ctx),
            evidence_dir=tmp_path / "evidence",
            logger=logger,
        )
    finally:
        await ctx.announcer.close()
        await rig.aclose()


@pytest_asyncio.fixture
async def stack_nine(tmp_path):
    """九块默认世界（总决赛 4+0 与单叠放 1+1 场景，#1421/#1816/#1819；表面复检走生产默认门）。"""
    async for ns in _make_stack(tmp_path, nine_blocks=True):
        yield ns


def _load_report(evidence_dir: Path) -> dict:
    reports = sorted(evidence_dir.glob("report_task2_*.json"))
    assert len(reports) == 1, f"期望恰一份任务二报告，得到 {len(reports)}"
    return json.loads(reports[0].read_text(encoding="utf-8"))


def _load_assembly_json(evidence_dir: Path) -> dict:
    files = sorted(evidence_dir.glob("assembly_*.json"))
    assert files, "缺少解析后的装配指令 JSON"
    return json.loads(files[-1].read_text(encoding="utf-8"))


class TestFinalsFourPlusZero:
    @pytest.mark.asyncio
    @pytest.mark.timeout(220)  # 四步全流程（建档+四步抓放+复检）预计 60~120s（#697/#1816 批准口径）
    async def test_dynamic_four_step_all_success(self, stack_nine, wait_until):
        """4+0 动态总步数：四步「方块→托盘」全成功——整卡 report completed=4、
        引擎四块 IN_SLOT 且槽位色配、播报四句步首预告、证据含四步 JSON。"""
        stack = stack_nine
        orch = stack.orch
        stack.ctx.ai = MockAI(intent="task2", assembly_tasks=ASSEMBLY_4_0)
        images_before = set(stack.image_dir.glob("00_*"))

        async with drive_orchestrator(orch):
            await stack.speech.emit_wakeup()
            assert orch.state is AgentState.WAITING
            await stack.speech.emit_asr("开始装配")
            await wait_until(
                lambda: orch.state is AgentState.IDLE and any(stack.evidence_dir.glob("report_task2_*")),
                timeout=_COMPLETION_TIMEOUT_S,
            )

        # CAPTURE 真到达仿真（任务流多次拍照落盘新渲染图）
        assert set(stack.image_dir.glob("00_*")) - images_before

        # 诊断：任务未全成功时 dump 报告与错误日志（断言消息内嵌，xdist 下 print 不可见）
        _report = _load_report(stack.evidence_dir)
        _errors = [f"{m}.{a}: {d}" for m, a, d in stack.logger.entries if "error" in a or "fail" in a]
        assert any(f.endswith("task_done.wav") for f in stack.speech.files), (
            "任务未全成功：\n"
            + json.dumps(_report, ensure_ascii=False, indent=2)
            + "\n=== 错误日志 ===\n"
            + "\n".join(_errors)
            + "\n=== 播报 ===\n"
            + "\n".join(stack.speech.spoken)
        )

        # 播报：总起句含动态步数 4；步首预告四句按任务序
        opening = [s for s in stack.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 4 步。"]
        previews = [s for s in stack.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            "第1步，把蓝方块放到橙托盘上。",
            "第2步，把绿方块放到蓝托盘上。",
            "第3步，把紫方块放到绿托盘上。",
            "第4步，把青方块放到黄托盘上。",
        ]

        # 引擎真值：四块 IN_SLOT + 槽位色配（color_matched 等价不变量）
        def _assert_in_slot(color: BlockColor, slot: BlockColor) -> None:
            block = next(b for b in stack.world.blocks if b.color is color)
            assert block.state is BlockState.IN_SLOT, f"{color} 未入槽"
            assert stack.world.tray.slot_at(block.x, block.y) is slot, f"{color} 槽位不匹配"

        _assert_in_slot(BlockColor.BLUE, BlockColor.ORANGE)
        _assert_in_slot(BlockColor.GREEN, BlockColor.BLUE)
        _assert_in_slot(BlockColor.PURPLE, BlockColor.GREEN)
        _assert_in_slot(BlockColor.CYAN, BlockColor.YELLOW)
        # 未被本卡消费的源块仍在台面（红/橙/黄/粉/棕留在源区）
        assert next(b for b in stack.world.blocks if b.color is BlockColor.RED).state is BlockState.ON_TABLE
        assert next(b for b in stack.world.blocks if b.color is BlockColor.PINK).state is BlockState.ON_TABLE

        # 工作区公开接口：四步已放置 + 槽占用
        for src, dst in (("蓝", "橙"), ("绿", "蓝"), ("紫", "绿"), ("青", "黄")):
            assert stack.ctx.workspace.placement_of(src) == dst
            assert stack.ctx.workspace.is_tray_occupied(dst)

        # 整卡报告：completed=4 / uncompleted=0 / status=completed
        report = _load_report(stack.evidence_dir)
        assert report["success"] is True
        assert report["status"] == "completed"
        assert report["card_total"] == 4
        assert report["completed"] == 4
        assert report["uncompleted"] == 0
        assert [s["status"] for s in report["steps"]] == ["completed"] * 4
        # 解析 JSON：四字段契约（seq/block_color/target_kind/target_color）齐全
        parsed = _load_assembly_json(stack.evidence_dir)
        assert parsed["card_total"] == 4
        assert [t["target_kind"] for t in parsed["tasks"]] == ["tray"] * 4


def _fmt_probe_measurement(label: str, m: SurfaceMeasurement) -> str:
    """单次表面测量 → 一行诊断（各门数值输出绝对量，便于对照默认门/校准门）。"""
    if m.selected is None:
        return f"{label}: failure={m.failure}（空检出）帧={m.image_path}"
    parts = [f"{label}: failure={m.failure} 实测xy=({m.selected.x:.4f},{m.selected.y:.4f})"]
    if m.distance_m is not None:
        parts.append(f"中心距={m.distance_m * 1000:.2f}mm")
    if m.assessment is not None:
        alts = ",".join(f"{k}={v * 1000:.2f}mm" for k, v in m.assessment.alternative_edge_errors_m.items())
        parts.append(
            f"层判别={m.assessment.status}(期望层边RMS={m.assessment.edge_error_m * 1000:.2f}mm 替代层{{{alts}}})"
        )
    if m.angle_delta_deg is not None:
        parts.append(f"角差={m.angle_delta_deg:+.2f}°")
    return " ".join(parts)


async def _probe_stack_recheck(stack) -> list[str]:
    """叠放复检失败分解：公开接口直测承载 S+H 与顶层 S+2H（单拍，不归中）。

    只读世界现状（复检失败后青已释放于蓝顶、不再触碰）；输出各门绝对数值，
    供对照生产默认门（1mm/2°/1mm、边 RMS 1mm）定位失败门。注意：复检失败后
    承载蓝顶面多被青遮挡，承载直测可能命中槽面印刷（层判别呈 slot 即为此情形）。
    """
    blue_xy = stack.ctx.workspace.support_hint("蓝")
    if blue_xy is None:
        return ["蓝块无承载记录（入槽步未确认），无法直测叠放复检"]
    vision = stack.ctx.vision
    pose = await stack.ctx.robot.get_pose()
    geometry = vision.geometry_snapshot()
    lines = []
    support_m = await vision.measure_block_on_surface(
        "蓝",
        pose,
        waypoint=TARGET_AREA_OBS,
        geometry=geometry,
        surface=ObservationSurface.SUPPORT_BLOCK,
        expected_xy=blue_xy,
    )
    lines.append(_fmt_probe_measurement("承载蓝 S+H", support_m))
    top_m = await vision.measure_block_on_surface(
        "青",
        pose,
        waypoint=TARGET_AREA_OBS,
        geometry=geometry,
        surface=ObservationSurface.STACK_TOP,
        expected_xy=blue_xy,
    )
    lines.append(_fmt_probe_measurement("顶层青 S+2H（仅层判别+中心门）", top_m))
    if support_m.selected is not None and support_m.pixel is not None and support_m.failure is None:
        top_gated = await vision.measure_block_on_surface(
            "青",
            pose,
            waypoint=TARGET_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=blue_xy,
            support=support_footprint(support_m, geometry=geometry),
        )
        lines.append(_fmt_probe_measurement("顶层青 S+2H（含足迹/角差门）", top_gated))
    return lines


class TestFinalsSingleStack:
    @pytest.mark.asyncio
    @pytest.mark.timeout(220)  # 两步全流程（建档+抓放+叠放复检）预计 30~60s，上限同 4+0 口径
    async def test_single_stack_success(self, stack_nine, wait_until):
        """单叠放 1+1：蓝入黄槽 + 青叠蓝（target_kind=block）全成功——整卡
        report completed=2、引擎青块精确承载蓝块顶（蓝在黄槽）、播报含叠放
        步预告、报告叠放步 target_kind/dependency_seq 契约。

        表面复检走生产默认门（issue #1819 复检前已修回目标区观察位再拍，
        实测各门余量充足：中心 0.13mm/边 RMS 0.42mm/角差 0°/足迹零越界）。
        """
        stack = stack_nine
        orch = stack.orch
        stack.ctx.ai = MockAI(intent="task2", assembly_tasks=ASSEMBLY_1_1)
        images_before = set(stack.image_dir.glob("00_*"))

        async with drive_orchestrator(orch):
            await stack.speech.emit_wakeup()
            assert orch.state is AgentState.WAITING
            await stack.speech.emit_asr("开始装配")
            # 成功回 IDLE；持块中止（承载再测失守等）按设计停 ERROR 待人工
            # （HaltRequired 口径）——两者都是整卡终态，都放行到结果断言
            await wait_until(
                lambda: (
                    any(stack.evidence_dir.glob("report_task2_*")) and orch.state in (AgentState.IDLE, AgentState.ERROR)
                ),
                timeout=_COMPLETION_TIMEOUT_S,
            )

        # CAPTURE 真到达仿真（任务流多次拍照落盘新渲染图）
        assert set(stack.image_dir.glob("00_*")) - images_before

        # 诊断：任务未全成功时 dump 报告/错误日志/播报 + 直测复检各门数值
        if not any(f.endswith("task_done.wav") for f in stack.speech.files):
            _report = _load_report(stack.evidence_dir)
            # 全量日志：task2_halted（halt 原因含 phase）与 task_optical_centering
            # （各次复检粗拍/精拍坐标）都在普通 action 名下，不能只筛 error/fail
            _logs = [f"{m}.{a}: {d}" for m, a, d in stack.logger.entries]
            _probe = await _probe_stack_recheck(stack)
            pytest.fail(
                "任务未全成功：\n"
                + json.dumps(_report, ensure_ascii=False, indent=2)
                + "\n=== 全量日志 ===\n"
                + "\n".join(_logs)
                + "\n=== 播报 ===\n"
                + "\n".join(stack.speech.spoken)
                + "\n=== 复检直测（公开接口单拍，数值为绝对量） ===\n"
                + "\n".join(_probe)
            )

        # 播报：总起句含动态步数 2；步首预告两句按任务序（叠放步文案「叠放到」）
        opening = [s for s in stack.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 2 步。"]
        previews = [s for s in stack.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            "第1步，把蓝方块放到黄托盘上。",
            "第2步，把青方块叠放到蓝方块上。",
        ]

        # 引擎真值：蓝 IN_SLOT 黄槽；青精确承载蓝顶（底高差 = 块高，XY 亚毫米）
        blue = next(b for b in stack.world.blocks if b.color is BlockColor.BLUE)
        cyan = next(b for b in stack.world.blocks if b.color is BlockColor.CYAN)
        assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
        assert stack.world.tray.slot_at(blue.x, blue.y) is BlockColor.YELLOW, "蓝槽位不匹配"
        assert stack.world.tray.slot_at(cyan.x, cyan.y) is BlockColor.YELLOW, "青未落在黄槽 footprint 内"
        assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
            f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
        )
        assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

        # 工作区公开接口：蓝入黄槽已确认、青叠放占用蓝承载顶（不计入槽）
        assert stack.ctx.workspace.placement_of("蓝") == "黄"
        assert stack.ctx.workspace.is_tray_occupied("黄")
        assert stack.ctx.workspace.placement_of("青") is None
        assert stack.ctx.workspace.is_support_occupied("蓝")

        # 整卡报告：completed=2 / uncompleted=0；叠放步 target_kind=block 契约
        report = _load_report(stack.evidence_dir)
        assert report["success"] is True
        assert report["status"] == "completed"
        assert report["card_total"] == 2
        assert report["completed"] == 2
        assert report["uncompleted"] == 0
        assert [s["status"] for s in report["steps"]] == ["completed"] * 2
        stack_step = report["steps"][1]
        assert stack_step["target_kind"] == "block"
        assert stack_step["target_color"] == "蓝"
        # dependency_seq 现行契约仅在 blocked 路径填充（task.py 依赖阻断分支），
        # 完成步为 None——成功路径不锁该字段
        # 解析 JSON：四字段契约 + 叠放步 target_kind=block
        parsed = _load_assembly_json(stack.evidence_dir)
        assert parsed["card_total"] == 2
        assert [t["target_kind"] for t in parsed["tasks"]] == ["tray", "block"]
