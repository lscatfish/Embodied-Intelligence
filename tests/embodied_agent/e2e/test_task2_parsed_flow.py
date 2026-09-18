# SPDX-License-Identifier: Apache-2.0
"""已解析任务直入任务二抓放 E2E：BJ1 场景 6+0 / 6+1 / 5+1（#1851）。

在 #1850（bj1 布局 fixture + runtime 航点）与 #1853（完整标定回放发布真实
模型 + 平面档案）之上，把「已解析装配指令」直入 `AssemblyTaskRunner.execute_one`
逐条执行（E2E 直驱不经 `start()`——拍照解析/复述/整卡报告 JSON 归 orchestrator
链路，本票以 StepOutcome 序列 + summarize_steps + SimWorld 真值为验收口径）。

fixture 链（session 级）：bj1_rig（启动 + 四挡 FAST）→ calibrated（#1853 标定
回放，发布真实模型/平面档案）→ parsed_rig（世界切 bj1-3 九块 + AgentContext
装配）。setup 墙钟归第一个消费测试（rig 冷启动 ~10s + 标定 ~30s），后续零 setup。

config 口径：四挡 FAST + 抓放仿真既定覆盖（grip/release settle=0、z_lower=0、
grip_press=0.010——照抄 test_task2_linked_flow/test_finals 抓放先例；「settle
不动」约束针对 #1853 标定触摸链，抓放链仿真无真空物理、settle 只作等待墙钟，
两先例均置 0）+ vision_backend/image_dir 对齐生产（真实模型解算消费）。

已知风险（#1854，主代理先告知不改数据）：bj1-3 绿/橙块在 source_area_obs 帧
内被边缘裁切、四角拟合检出 0——6+0 数据表 seq=2 用绿、seq=3 用橙作源块，生产
链路 VisualSearcher 视觉搜索应消化首拍失败；若实测仍失败按主代理口径「如实
失败不改数据表」，失败详情（步/门/日志/检测证据）写进交付报告裁决开 issue。

预算口径：每测试独立 @pytest.mark.timeout(220)（硬顶即 pyproject）；单步抓放
~15~30s（test_finals 基线），6~7 步场景 90~210s，实测墙钟分段见 devlog。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from robot_protocol.pose import quaternion_angle_deg
from simulator.world.entities import BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 本目录 / agent / speech / tests/simulator 入 sys.path（rig/step/speech testkit 符号）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from calibration_replay import replay_bj1_calibration  # noqa: E402
from linked_rig_testkit import load_layout_fixture, start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI  # noqa: E402
from test_bj1_layout_rig import default_runtime_config_root  # noqa: E402
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.registry import task2_factory  # noqa: E402
from embodied_agent.agent.tasks.assembly.report import summarize_steps  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402

# 布局 fixture 根（与 linked_rig_testkit 同目录推导；受版本控制数据，#1850）
_LAYOUT_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sim_layouts"

# ─── 三组固定数据（issue 定稿，逐字照抄不许改，#1851） ───

SIX_PLUS_ZERO = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="紫", target_kind="tray", target_color="绿"),
)
SIX_PLUS_ONE = (*SIX_PLUS_ZERO, AssemblyTask(seq=7, block_color="青", target_kind="block", target_color="蓝"))
FIVE_PLUS_ONE = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="青", target_kind="block", target_color="蓝"),
)


def _reset_world_to_bj1_3(rig) -> None:
    """世界重摆为 bj1-3 九块布局（世界对象身份不变——服务端持有引用）。

    apply_layout 持有中拒绝（场景收尾无持块 ✓）；apply 后块 height 回退 edge
    （青/粉/棕 0.028），apply_block_heights 恢复等高 30mm（#1850 同口径）。
    """
    rig.world.apply_layout(load_layout_fixture("bj1-3", layout_root=_LAYOUT_FIXTURE_ROOT, nine_blocks=True))
    rig.world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in rig.world.blocks})


async def run_parsed_tasks(runner, tasks, *, motion, workspace) -> tuple:
    """测试侧驱动（不进生产）：清局 → 逐条 execute_one，收集 StepOutcome 序列。"""
    workspace.reset_game()
    outcomes = []
    total = len(tasks)
    for task in tasks:
        outcomes.append(await runner.execute_one(task, total, motion=motion))
    return tuple(outcomes)


def _prepare_scene(ns, scene: str) -> Path:
    """场景准备：独立证据目录（每场景 EvidenceStore 独立实例，报告互不污染）。"""
    scene_dir = ns.base_dir / scene
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    return scene_dir


def _dump_outcome_summary(scene_dir: Path, outcomes: tuple, report, world) -> Path:
    """四件套序列化落盘（StepOutcome 序列 + 汇总 + 世界真值；#1852 trace 与人查消费）。"""
    scene_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": report.status.value,
        "card_total": report.card_total,
        "completed": report.completed,
        "uncompleted": report.uncompleted,
        "steps": [asdict(step) for step in outcomes],
        "world_truth": {
            block.color.value: {
                "x": block.x,
                "y": block.y,
                "z": block.z,
                "state": block.state.value,
                "slot": (world.tray.slot_at(block.x, block.y).value if world.tray.slot_at(block.x, block.y) else None),
            }
            for block in world.blocks
        },
    }
    path = scene_dir / "outcome_summary.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _fail_with_diagnostics(ns, outcomes: tuple, world, headline: str) -> None:
    """失败诊断（照 test_finals 模式）：dump recorder 全量 + outcomes + 世界真值。"""
    logs = [f"{module}.{action}: {data}" for module, action, data in ns.recorder.entries]
    steps = [
        f"seq={o.seq} {o.source_color}→{o.target_kind}:{o.target_color} status={o.status} reason={o.reason}"
        for o in outcomes
    ]
    truth = [f"{b.color.value:8s} x={b.x:.4f} y={b.y:.4f} z={b.z:.4f} state={b.state.value}" for b in world.blocks]
    pytest.fail(
        f"{headline}\n=== 步骤结果 ===\n"
        + "\n".join(steps)
        + "\n=== 世界真值 ===\n"
        + "\n".join(truth)
        + "\n=== 全量日志 ===\n"
        + "\n".join(logs)
    )


# ─── fixture 链（session 级：setup 墙钟归第一个消费测试） ───


@pytest.fixture(scope="session")
def runtime_config_root() -> Path:
    """主仓库 runtime_config/（薄包装——解析函数复用 #1850 单一实现）。"""
    root = default_runtime_config_root()
    if root is None:
        pytest.skip("主仓库 runtime_config/ 本地资产缺失（可经 EMBODIED_RUNTIME_CONFIG 指定；见 tests/AGENTS.md 登记）")
    return root


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def calibrated(tmp_path_factory, runtime_config_root: Path):
    """阶段 1：bj1 rig + #1853 完整标定回放 → 发布产物文件路径（rig 用毕即关）。

    与抓放阶段分用两个 rig：#1850 口径下 apply_layout 有块集一致性校验（九块
    存档只能应用于 nine_blocks=True 构造的世界），六块标定世界无法原地切九块
    布局、SimWorld 无块集切换公开接口——先后双 rig（单 rig 存活、全程公开接口）
    是不改 src 的唯一通路；标定产物经 CameraModelStore 持久化文件跨 rig 移植。
    """
    tmp = tmp_path_factory.mktemp("calib")
    rig = await start_linked_rig(tmp, layout_name="bj1", runtime_root=runtime_config_root)
    # 标定链 config（#1853 口径：四挡 FAST + vision_backend/image_dir 生产对齐；
    # settle 不动——标定触摸链语义）
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    try:
        recorder = TraceRecorder()
        calibration = await replay_bj1_calibration(rig, tmp_path=tmp, recorder=recorder)
        assert calibration.model_fingerprint, "标定回放未发布模型"
        assert calibration.point_count == 27
        stored = await asyncio.to_thread(rig.store.load)
        assert stored is not None and stored.plane_archives is not None
        yield SimpleNamespace(model_file=rig.store.path, calibration=calibration, calibration_recorder=recorder)
    finally:
        await rig.aclose()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def parsed_rig(calibrated, tmp_path_factory, runtime_config_root: Path):
    """阶段 2：bj1-3 九块 rig + 真实标定产物移植 + AgentContext（照 test_finals 装配）。

    rig 启动发布会写合成基线——启动后以发布文件覆盖 store 路径并显式
    backend.reload()（公开接口），抓放链消费真实模型/平面档案（reference_pose =
    示教姿态族，姿态守卫解除）。
    """
    ns = calibrated
    base_dir = tmp_path_factory.mktemp("parsed")
    rig = await start_linked_rig(base_dir, layout_name="bj1-3", runtime_root=runtime_config_root)
    # 抓放仿真既定覆盖（照抄 test_task2_linked_flow/test_finals；#1851 报告说明口径选择）
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(base_dir)
    # 真实模型解算消费：检测策略与证据目录对齐生产
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    # 标定产物移植（阶段 1 发布文件覆盖合成基线 + 显式重载）
    shutil.copyfile(ns.model_file, rig.store.path)
    rig.backend.reload()
    transplanted = await asyncio.to_thread(rig.store.load)
    assert transplanted is not None and transplanted.plane_archives is not None, "标定产物移植失败"
    assert transplanted.fingerprint == ns.calibration.plane_fingerprint, "移植指纹与发布指纹不一致"

    speech = FakeSpeechClient()
    recorder = TraceRecorder()
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=rig.vision,
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(base_dir / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task2", assembly_tasks=[]),  # 直驱不经 AI 解析，占位
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(base_dir / "evidence")),
        stations=ObservationStationStore(str(base_dir / "observation_stations.json")),
        gui=None,
        logger=recorder,
    )
    try:
        yield SimpleNamespace(
            rig=rig,
            ctx=ctx,
            recorder=recorder,
            speech=speech,
            calibration=ns.calibration,
            base_dir=base_dir,
        )
    finally:
        await ctx.announcer.close()


# ─── 四个测试（render_gpu 组内按定义序串行） ───


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_calibration_replayed_and_published(parsed_rig) -> None:
    """标定基线断言（承担 fixture 链 setup 墙钟：rig 冷启动 + 标定回放）。"""
    ns = parsed_rig
    calibration = ns.calibration
    assert calibration.point_count == 27
    assert calibration.model_fingerprint and calibration.plane_fingerprint
    stored = await asyncio.to_thread(ns.rig.store.load)
    assert stored is not None and stored.plane_archives is not None
    # 消费的是真实发布而非合成基线：reference_pose 为示教姿态族（与 FLANGE_DOWN
    # 夹角 ~90°，合成基线 reference = capture_home 的 FLANGE_DOWN）
    angle = quaternion_angle_deg(stored.model.reference_pose.quaternion, FLANGE_DOWN_QUATERNION)
    assert angle > 45.0, f"reference_pose 与 FLANGE_DOWN 夹角 {angle:.1f}°（疑似合成基线未丢弃）"


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_six_plus_zero_full_card(parsed_rig) -> None:
    """6+0 全入槽：六步 completed + 槽色逐一匹配 + 整卡 COMPLETED + workspace 占用。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_6plus0")
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    outcomes = await run_parsed_tasks(runner, SIX_PLUS_ZERO, motion=motion, workspace=ns.ctx.workspace)
    report = summarize_steps(6, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"6+0 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    # SimWorld 真值：六块 IN_SLOT 且槽色逐一匹配（数据表映射）
    expected_slot = {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}
    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    for zh_color, zh_slot in expected_slot.items():
        block = blocks[zh_color]
        assert block.state is BlockState.IN_SLOT, f"{zh_color} 未入槽（{block.state.value}）"
        slot = ns.rig.world.tray.slot_at(block.x, block.y)
        assert slot is not None and slot.value == zh_slot, f"{zh_color} 槽位 {slot} ≠ {zh_slot}"

    # workspace 占用口径 + 追加三色仍台面散块
    for zh_color, zh_slot in expected_slot.items():
        assert ns.ctx.workspace.placement_of(zh_color) == zh_slot
        assert ns.ctx.workspace.is_tray_occupied(zh_slot)
    for extra in ("青", "粉", "棕"):
        assert blocks[extra].state is BlockState.ON_TABLE, extra
        assert ns.ctx.workspace.placement_of(extra) is None

    # 视觉证据：每步至少一张定位/复检帧
    for step in outcomes:
        assert step.image_evidence, f"seq={step.seq} 无图像证据"


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_six_plus_one_stack(parsed_rig) -> None:
    """6+1：六步入槽 + 青叠蓝全成功——叠放真值（底高差=块高、XY 亚毫米）+ dependency_seq。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_6plus1")
    _reset_world_to_bj1_3(ns.rig)
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    outcomes = await run_parsed_tasks(runner, SIX_PLUS_ONE, motion=motion, workspace=ns.ctx.workspace)
    report = summarize_steps(7, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"6+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    # 叠放真值（照 test_finals TestFinalsSingleStack 口径）：蓝在紫槽（seq=4），青承载蓝顶
    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    slot = ns.rig.world.tray.slot_at(blue.x, blue.y)
    assert slot is not None and slot.value == "紫", f"蓝槽位 {slot} ≠ 紫"
    assert ns.rig.world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

    # 叠放步契约：dependency_seq = 承载步（蓝入紫槽 = seq 4）
    stack_step = outcomes[6]
    assert stack_step.dependency_seq == 4, f"叠放步 dependency_seq={stack_step.dependency_seq} ≠ 4"
    assert ns.ctx.workspace.is_support_occupied("蓝")


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_five_plus_one_stack(parsed_rig) -> None:
    """5+1：五步入槽 + 青叠蓝（seq=6，承载 seq=4）全成功，同 6+1 叠放口径。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_5plus1")
    _reset_world_to_bj1_3(ns.rig)
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    outcomes = await run_parsed_tasks(runner, FIVE_PLUS_ONE, motion=motion, workspace=ns.ctx.workspace)
    report = summarize_steps(6, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"5+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    slot = ns.rig.world.tray.slot_at(blue.x, blue.y)
    assert slot is not None and slot.value == "紫", f"蓝槽位 {slot} ≠ 紫"
    assert ns.rig.world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

    stack_step = outcomes[5]
    assert stack_step.dependency_seq == 4, f"叠放步 dependency_seq={stack_step.dependency_seq} ≠ 4"
    assert ns.ctx.workspace.is_support_occupied("蓝")
