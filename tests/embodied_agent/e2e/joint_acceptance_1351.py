# SPDX-License-Identifier: Apache-2.0
"""#1351 sim+agent 联合验收脚本（issue #1368 W6，本机运行、不进 CI）。

本脚本是 **独立验收脚本**（非 pytest 用例，pytest 只收集 ``test_*.py``，本文件
不满足命名不会被收集）：仿真世界 + 真实 agent 服务对象全栈联动（复用
``tests/embodied_agent/e2e/linked_rig_testkit.py`` 已有基建），在本机运行、
不进 CI（tests/AGENTS.md「skipif 登记」口径）。

验收场景（#1368 票面，承接 #1333 方案 §12 与三层验收共识）：

- 动态步数（4+0，不固定 5/6/7）
- 5+0 / 6+0（合法组合）
- 5+1 叠放（承载块重观测 + 独立 BlockOnBlockRelation）
- 重复引用（同一目标多次引用 → 运行时占用阻断）
- 局部解析错误（中间步骤 unresolved，其余步骤继续）
- 部分完成（部分步骤跳过 → COMPLETED_WITH_SKIPS）

断言不只步骤数量：**目标类型 / 实例解析 / 关系状态 / 依赖阻断 / 播报 / 三态**
全部覆盖。

关键装配决策（相对既有 e2e 测试的差异与理由，见 e2e/AGENTS.md）：

- **MANUAL 高度模式**：预填人工高度档案并切 MANUAL，任务二跳过开局多目建档
  （`BlockHeightCatalogBuilder.build` 只在 MULTIVIEW 模式执行），步骤高度全部
  来自人工档案——绕开「OpenCV 默认颜色判据对渲染色检出不可靠」（e2e 既有测试
  裁剪为单蓝块正是此约束），使**多块世界**（5+1/6+0 需 5~6 块）可全流程装配。
- **观察链路全走 LinkedVisionProxy 世界真值**（同 test_task2_linked_flow）：
  采图经真帧源落盘、观测内容 = 仿真真值槽/块候选，机械臂/视觉 TCP 全真实，
  仅 AI/语音/观测采图为合法 I/O 边界替身（tests/AGENTS.md 纪律 4）。

运行方式（需 playwright + 系统 Edge + GPU，本机全量口径）：

    uv run python tests/embodied_agent/e2e/joint_acceptance_1351.py

退出码：全部场景通过 = 0；任一失败 = 1（打印失败详情与报告路径）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.models import HeightSourceMode
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.sites import ObservationSiteStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tray_profile.store import TrayProfileStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask, UnresolvedAssemblyStep
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.multiview import MultiViewHeightMeasurement, TaskMotionMultiviewAdapter
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
)
from simulator.world.entities import Block, BlockColor, BlockState
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 跨目录复用 testkit（与 e2e 目录既有测试同款路径插入）：linked_rig_testkit /
# test_task2_linked_flow（LinkedVisionProxy 观察替身与观察位定值单一事实源）/
# step_testkit / speech_testkit / render_testkit
_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent / "agent", _HERE.parent / "speech", _HERE.parents[2] / "simulator"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402
from test_task2_linked_flow import (  # noqa: E402  LinkedVisionProxy 与观察位定值单一事实源
    SOURCE_OBS_POSE,
    TARGET_OBS_POSE,
    TASK_CARD_OBS_POSE,
    LinkedVisionProxy,
    linked_tray_profile,
)

# 完成条件轮询上限（秒）：单场景全流程含渲染预计 10~25s（#697 风险 3 批准口径）
_COMPLETION_TIMEOUT_S = 90.0


# ─── 通用装配 ───


def _tray(seq: int, block_zh: str, target_zh: str) -> AssemblyTask:
    """入槽步骤（新契约扁平四字段）。"""
    return AssemblyTask(seq=seq, block_color=block_zh, target_kind="tray", target_color=target_zh)


def _stack(seq: int, block_zh: str, target_zh: str) -> AssemblyTask:
    """叠放步骤（目标 = 已确认落槽承载方块）。"""
    return AssemblyTask(seq=seq, block_color=block_zh, target_kind="block", target_color=target_zh)


# 六块布局（工作台局部系，x=-0.10 列 y 展开，间距 0.06m；MANUAL 高度模式无需多目
# 测量、观察链全走世界真值，不依赖 OpenCV 对渲染色检出，故多块可同框）
_SIX_BLOCK_LAYOUT = (
    (BlockColor.RED, -0.10, -0.15),
    (BlockColor.ORANGE, -0.10, -0.09),
    (BlockColor.YELLOW, -0.10, -0.03),
    (BlockColor.GREEN, -0.10, 0.03),
    (BlockColor.BLUE, -0.10, 0.09),
    (BlockColor.PURPLE, -0.10, 0.15),
)

# 五条入槽配对（5+0 / 5+1 复检帧脚本按此出帧，颜色与 default_world 六槽自洽）
_FIVE_TRAY_STEPS = (("红", "黄"), ("绿", "红"), ("蓝", "绿"), ("紫", "蓝"), ("橙", "紫"))

# 人工高度档案（MANUAL 模式）：全部所需色 30mm（default_world 方块边长）
_MANUAL_HEIGHTS_MM = {color: 30.0 for color in ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")}


async def _wait_until(predicate, *, timeout: float = _COMPLETION_TIMEOUT_S, interval: float = 0.1) -> None:
    """轮询等待（独立脚本无 pytest wait_until fixture，自建等价实现）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise TimeoutError(f"等待超时（{timeout}s）")


async def _build_stack(
    tmp: Path, *, blocks: list[tuple[BlockColor, float, float]], tasks, unresolved=()
) -> SimpleNamespace:
    """全栈 rig + AgentContext/orchestrator 装配（MANUAL 高度模式 + 世界真值观察）。

    与 test_task2_linked_flow.stack fixture 同构，差异：
    - 世界块列表参数化（多块场景不复用单蓝块裁剪）；
    - MANUAL 高度模式（预填人工档案 + request_mode），任务二跳过开局多目建档。
    """
    rig = await start_linked_rig(tmp)
    rig.world.blocks[:] = [Block(color=color, x=x, y=y, yaw=0.0) for color, x, y in blocks]
    # 自定义多块布局必须镜像到物理引擎（引擎 = 位姿权威）：不 sync 则首次真实渲染
    # 经 refresh_block 把方块位姿打回 default_world 布局（红/橙/黄 x=-0.20 列）——
    # 复检帧「块盖在槽上」标记随之错位、关系全标 ANOMALOUS、叠放前置依赖缺失
    rig.world.sync_entities_to_engine()
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    for key in ("hover", "descend", "ascend", "travel"):
        setattr(rig.config, f"speed_gear_{key}", "FAST")
    rig.config.speech_assets_dir = str(tmp)

    rig.waypoints.set(TASK_CARD_OBS, TASK_CARD_OBS_POSE)
    rig.waypoints.set(SOURCE_AREA_OBS, SOURCE_OBS_POSE)
    rig.waypoints.set(TARGET_AREA_OBS, TARGET_OBS_POSE)
    # 多目换位子站（本脚本 MANUAL 模式不消费，保留接线完整性）
    rig.waypoints.set(
        "source_sub_1", RobotPose(SOURCE_OBS_POSE.x + 0.15, SOURCE_OBS_POSE.y, 0.4, *FLANGE_DOWN_QUATERNION)
    )
    sites = ObservationSiteStore(str(tmp / "observation_sites.json"))
    sites.add_sub_site("source_main")

    speech = FakeSpeechClient()
    workspace = AssemblyWorkspace(FakeCompensation())
    cancel = CancellationGuard()
    proxy = LinkedVisionProxy(rig.vision, rig.world)
    # 静态托盘构型档案（#1339 W2）：受控建档替身（真值局部化，与 stack fixture
    # 同一 linked_tray_profile 单一事实源），bootstrap_tray 消费
    tray_profile_store = TrayProfileStore(tmp / "tray_profile")
    tray_profile_store.save(linked_tray_profile(rig.world))
    height_explorer = ObservationExplorer(
        robot=rig.robot_service,
        vision=proxy,
        workspace=workspace,
        sites=sites,
        log=lambda module, action, data: None,
        cancel=cancel,
        tray_profile_store=tray_profile_store,
    )
    # MANUAL 高度模式（联合验收关键决策，见模块 docstring）：预填档案 + 切模式，
    # 任务二 start_session 得到 MANUAL 模式 → 跳过开局多目建档 → 多块世界可行
    height_store = ManualHeightProfileStore(tmp / "assembly" / "manual_block_heights.json")
    height_store.save(expected_revision=1, heights_mm=_MANUAL_HEIGHTS_MM)
    heights = BlockHeightService(height_store)
    heights.request_mode(HeightSourceMode.MANUAL, request_text="联合验收使用人工高度")
    height_builder = BlockHeightCatalogBuilder(
        explorer=height_explorer,
        multiview=MultiViewHeightMeasurement(robot=rig.robot_service, vision=proxy, settle_delay_s=0.0),
        heights=heights,
        vision=proxy,
        sites=sites,
        cancel=cancel,
        log=lambda module, action, data: None,
        multiview_motion_factory=lambda motion: TaskMotionMultiviewAdapter(motion, rig.robot_service, area="source"),
    )
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=proxy,
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task2", assembly_tasks=tasks, assembly_unresolved=unresolved),
        workspace=workspace,
        evidence=EvidenceStore(str(tmp / "evidence")),
        sites=sites,
        multiview=MultiViewHeightMeasurement(robot=rig.robot_service, vision=proxy, settle_delay_s=0.0),
        gui=None,
        logger=None,
        cancel=cancel,
        heights=heights,
        height_builder=height_builder,
        explorer=height_explorer,
        tray_profiles=tray_profile_store,
    )
    return SimpleNamespace(
        world=rig.world,
        speech=speech,
        ctx=ctx,
        orch=AgentOrchestrator(ctx, height_service=heights),
        evidence_dir=tmp / "evidence",
        rig=rig,
        tmp=tmp,
    )


async def _run_task2(stack, *, tasks_label: str) -> dict:
    """语音事件链驱动任务二全流程，等待收口后读取三态报告。"""
    orch = stack.orch
    async with drive_orchestrator(orch):
        await stack.speech.emit_wakeup()
        assert orch.state is AgentState.WAITING
        await stack.speech.emit_asr("开始装配")
        await _wait_until(lambda: orch.state is AgentState.IDLE and any(stack.evidence_dir.glob("report_task2_*.json")))
    reports = sorted(stack.evidence_dir.glob("report_task2_*.json"))
    assert reports, f"[{tasks_label}] 无任务二报告落盘"
    return json.loads(reports[-1].read_text("utf-8"))


async def _scenario(name: str, *, blocks, tasks, unresolved=(), assert_fn) -> None:
    """运行单一验收场景并执行断言函数（统一报告/异常出口）。"""
    tmp = Path(tempfile.mkdtemp(prefix=f"1351_{name}_"))
    stack = await _build_stack(tmp, blocks=blocks, tasks=tasks, unresolved=unresolved)
    try:
        report = await _run_task2(stack, tasks_label=name)
        assert_fn(
            stack=stack, report=report, speech=stack.speech, world=stack.world, evidence_dir=stack.evidence_dir, tmp=tmp
        )
        print(f"[PASS] {name}")
    finally:
        # 同 test_task2_linked_flow teardown 口径：先停播报串行器再关 rig（防
        # 泄漏的 Announcer worker 跨场景残留）
        await stack.ctx.announcer.close()
        await stack.rig.aclose()


def _latest_report(stack) -> dict:
    reports = sorted(stack.evidence_dir.glob("report_task2_*.json"))
    return json.loads(reports[-1].read_text("utf-8"))


# ─── 验收场景 ───


async def scenario_dynamic_steps():
    """动态步数（4+0）：不固定 5/6/7，任务卡多少步 card_total 就是多少。"""

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        # 三态：4+0 全完成 = COMPLETED
        assert report["status"] == "completed", report["status"]
        assert report["card_total"] == 4, report["card_total"]
        assert report["done"] == 4, report
        # 目标类型 + 实例解析：全部 tray 步 target_kind/target_ref 槽身份
        assert [r["target_kind"] for r in report["tasks"]] == ["tray"] * 4
        assert all(r["target_ref"] is not None and r["target_ref"]["kind"] == "tray" for r in report["tasks"])
        assert all(r["target_ref"]["slot_id"] and r["target_ref"]["slot_id"].startswith("T_") for r in report["tasks"])
        # 关系状态：四槽占用 + 放置清单
        assert stack.ctx.workspace.placement_of("红") == "黄"
        assert stack.ctx.workspace.placement_of("绿") == "红"
        assert stack.ctx.workspace.placement_of("蓝") == "绿"
        assert stack.ctx.workspace.placement_of("紫") == "蓝"
        # 播报：总起句含动态步数 + 4 条步首预告
        assert any("共 4 步" in s for s in speech.spoken)
        assert len([s for s in speech.spoken if s.startswith("第") and "放到" in s]) == 4

    await _scenario(
        "dynamic_steps",
        blocks=[
            b
            for b in _SIX_BLOCK_LAYOUT
            if b[0] in (BlockColor.RED, BlockColor.GREEN, BlockColor.BLUE, BlockColor.PURPLE)
        ],
        tasks=[
            _tray(i, b, t) for i, (b, t) in enumerate((("红", "黄"), ("绿", "红"), ("蓝", "绿"), ("紫", "蓝")), start=1)
        ],
        assert_fn=check,
    )


async def scenario_five_zero():
    """5+0：五条全入槽（合法组合，#1338 §二.2）。"""

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        assert report["status"] == "completed", report["status"]
        assert report["card_total"] == 5 and report["done"] == 5, report
        assert [r["target_kind"] for r in report["tasks"]] == ["tray"] * 5
        assert all(r["target_ref"]["kind"] == "tray" for r in report["tasks"])
        # 关系状态：五槽占用
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if stack.ctx.workspace.is_tray_occupied(c)) == 5

    await _scenario(
        "five_zero",
        blocks=[b for b in _SIX_BLOCK_LAYOUT if b[0] is not BlockColor.YELLOW],
        tasks=[_tray(i, b, t) for i, (b, t) in enumerate(_FIVE_TRAY_STEPS, start=1)],
        assert_fn=check,
    )


async def scenario_six_zero():
    """6+0：六条全入槽（合法组合）。"""

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        assert report["status"] == "completed", report["status"]
        assert report["card_total"] == 6 and report["done"] == 6, report
        assert [r["target_kind"] for r in report["tasks"]] == ["tray"] * 6
        assert all(r["target_ref"]["kind"] == "tray" for r in report["tasks"])
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if stack.ctx.workspace.is_tray_occupied(c)) == 6

    await _scenario(
        "six_zero",
        blocks=list(_SIX_BLOCK_LAYOUT),
        tasks=[_tray(i, b, t) for i, (b, t) in enumerate(_FIVE_TRAY_STEPS + (("黄", "橙"),), start=1)],
        assert_fn=check,
    )


async def scenario_five_plus_one():
    """5+1：五条入槽 + 末条叠放。

    断言目标类型（block）/实例解析（target_ref 承载 instance_id）/关系状态
    （独立 BlockOnBlockRelation）/叠放承载重观测（support_locate 观测被消费）/
    播报（叠放文案逐字锁）/三态。
    """

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        assert report["status"] == "completed", report["status"]
        assert report["card_total"] == 6 and report["done"] == 6, report
        # 目标类型：前 5 条 tray、第 6 条 block
        assert [r["target_kind"] for r in report["tasks"]] == ["tray"] * 5 + ["block"]
        stack_step = report["tasks"][5]
        # 实例解析：叠放步 target_ref = block 承载实例（已确认落槽）
        assert stack_step["target_ref"]["kind"] == "block", stack_step["target_ref"]
        assert stack_step["target_ref"]["instance_id"], stack_step["target_ref"]
        support_instance = stack_step["target_ref"]["instance_id"]
        # 源实例：执行实际抓取的黄块实例
        assert stack_step["source_instance_id"], stack_step
        # 关系状态：叠放块（顶）与承载块（支撑）建立独立 BlockOnBlockRelation
        assert stack.ctx.workspace.block_on_block_supported(support_instance), "承载块应被叠放块支撑"
        top_id = stack.ctx.workspace.block_on_block_supported(support_instance)[0]
        assert stack.ctx.workspace.block_on_block_support(top_id) == support_instance
        # 叠放承载重观测：support_locate 观测被消费（世界真值支撑块仍在紫槽位）
        support_block = next(b for b in world.blocks if b.color is BlockColor.ORANGE)
        assert support_block.state is BlockState.IN_SLOT
        # 播报：总起句 + 叠放文案逐字锁（#1338 §八.3）
        assert any("共 6 步" in s for s in speech.spoken)
        assert "第6步，把黄方块叠放到橙方块上。" in speech.spoken
        assert "第5步，把橙方块放到紫托盘上。" in speech.spoken

    await _scenario(
        "five_plus_one",
        blocks=list(_SIX_BLOCK_LAYOUT),
        tasks=[_tray(i, b, t) for i, (b, t) in enumerate(_FIVE_TRAY_STEPS, start=1)] + [_stack(6, "黄", "橙")],
        assert_fn=check,
    )


async def scenario_repeated_reference():
    """重复引用：同一目标（黄托盘）被多次引用，第二次运行时占用阻断。

    断言依赖阻断（tray_occupied 跳过）/目标类型/实例解析/关系状态/三态。
    """

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        # 三态：1 完成 + 1 跳过 = COMPLETED_WITH_SKIPS
        assert report["status"] == "completed_with_skips", report["status"]
        assert report["done"] == 1 and report["skipped"] == 1, report
        assert [r["status"] for r in report["tasks"]] == ["completed", "skipped"]
        # 目标类型与依赖阻断：第二条失败原因为 tray_occupied、无依赖条目
        second = report["tasks"][1]
        assert second["target_kind"] == "tray"
        assert second["failure_reason"] == "tray_occupied", second["failure_reason"]
        assert second["dependency"] is None  # tray 步骤无前置依赖
        # 关系状态：黄槽被第一条占用
        assert stack.ctx.workspace.is_tray_occupied("黄")
        # 播报：第一条预告 + 第二条跳过原因句
        assert "第1步，把红方块放到黄托盘上。" in speech.spoken
        assert any("占用" in s for s in speech.spoken)

    await _scenario(
        "repeated_reference",
        blocks=[b for b in _SIX_BLOCK_LAYOUT if b[0] in (BlockColor.RED, BlockColor.GREEN)],
        tasks=[_tray(1, "红", "黄"), _tray(2, "绿", "黄")],
        assert_fn=check,
    )


async def scenario_partial_parse_error():
    """局部解析错误：中间步骤 unresolved（颜色未知），其余步骤继续。

    断言 unresolved 原因落报告 / 解析状态 / 三态 COMPLETED_WITH_SKIPS。
    """

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        assert report["parse_success"] is True  # 解析部分成功
        assert report["status"] == "completed_with_skips", report["status"]
        assert report["card_total"] == 3, report["card_total"]
        assert report["unresolved_total"] == 1, report
        assert report["done"] == 2, report
        # unresolved 原因与原始字段保留（#1338 §三.2）
        unresolved = report["unresolved_steps"]
        assert len(unresolved) == 1, unresolved
        assert "颜色无效 block_color" in unresolved[0]["reason"]
        assert unresolved[0]["raw"]["block_color"] == "白"
        # 可执行步骤不受连坐：unresolved 步以 status="unresolved" 归位报告 tasks
        # （同 test_agent_flow.test_middle_step_unresolved_keeps_others 生产口径）
        assert [r["seq"] for r in report["tasks"]] == [1, 2, 3]
        assert [r["status"] for r in report["tasks"]] == ["completed", "unresolved", "completed"]
        # 播报：unresolved 步保留原序号播报具体原因（#1338 §八.6，逐字锁）
        assert any("第2步任务指令解析未决，跳过" in s for s in speech.spoken)

    unresolved = UnresolvedAssemblyStep(
        array_index=1,
        raw={"seq": 2, "block_color": "白", "target_kind": "tray", "target_color": "黄"},
        reason="颜色无效 block_color",
        raw_seq=2,
    )
    await _scenario(
        "partial_parse_error",
        blocks=[b for b in _SIX_BLOCK_LAYOUT if b[0] in (BlockColor.RED, BlockColor.BLUE)],
        tasks=[_tray(1, "红", "黄"), _tray(3, "蓝", "绿")],
        unresolved=(unresolved,),
        assert_fn=check,
    )


async def scenario_partial_completion():
    """部分完成：源块缺失导致部分跳过（非重复引用场景）。

    断言依赖阻断（block_not_found）/实例解析失败/关系状态/播报/三态。
    """

    def check(*, stack, report, speech, world, evidence_dir, tmp):
        assert report["status"] == "completed_with_skips", report["status"]
        assert report["done"] == 2 and report["skipped"] == 1, report
        assert [r["status"] for r in report["tasks"]] == ["completed", "completed", "skipped"]
        # 依赖阻断：第三条源区无紫块 → block_not_found
        third = report["tasks"][2]
        assert third["failure_reason"] == "block_not_found", third["failure_reason"]
        # 目标类型仍正确解析（不因失败丢失）
        assert third["target_kind"] == "tray" and third["target_ref"]["kind"] == "tray"
        # 关系状态：前两条落槽占用
        assert stack.ctx.workspace.is_tray_occupied("黄") and stack.ctx.workspace.is_tray_occupied("绿")
        # 播报：前两条完成 + 第三条方块缺失句
        assert any("方块缺失" in s for s in speech.spoken)

    await _scenario(
        "partial_completion",
        blocks=[b for b in _SIX_BLOCK_LAYOUT if b[0] in (BlockColor.RED, BlockColor.BLUE)],
        tasks=[_tray(1, "红", "黄"), _tray(2, "蓝", "绿"), _tray(3, "紫", "红")],
        assert_fn=check,
    )


async def main() -> int:
    """依次运行全部验收场景；任一失败即返回 1（保留已落盘证据）。"""
    if not webgl_available():
        print("跳过：#1351 联合验收需 playwright + 系统 Edge + GPU（与 e2e 目录 skipif 登记一致）")
        return 0
    scenarios = [
        ("动态步数 4+0", scenario_dynamic_steps),
        ("5+0", scenario_five_zero),
        ("6+0", scenario_six_zero),
        ("5+1 叠放", scenario_five_plus_one),
        ("重复引用", scenario_repeated_reference),
        ("局部解析错误", scenario_partial_parse_error),
        ("部分完成", scenario_partial_completion),
    ]
    failed = 0
    for label, scenario in scenarios:
        try:
            await scenario()
        except Exception as exc:  # noqa: BLE001 - 验收脚本统一出口
            print(f"[FAIL] {label}: {type(exc).__name__}: {exc}")
            failed += 1
    print(f"\n#1351 联合验收完成：{len(scenarios) - failed}/{len(scenarios)} 场景通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
