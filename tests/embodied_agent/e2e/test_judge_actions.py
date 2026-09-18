# SPDX-License-Identifier: Apache-2.0
"""裁判安全校验纯逻辑测试（#1852 验收条款补证，Spec 评审 P1-1 + P2-5）。

覆盖 `judge_actions._reject_reason` 的两条无场景实证路径与基线可辨性：

- **GRIPPED 拒绝**：真实公开链构造持有（sim_world_testkit `_grip_block` =
  悬停直降 + `world.grip()` 引擎接触吸附，非直写 `toolhead.holding` 字段），
  搬运持有中方块被拒、世界不动、trace 有明确 rejected 事件；
- **持有中移托盘拒绝**：同一持有状态下移动托盘被拒、托盘位姿不动；
- **基线无 judge_move**（#1852 验收「无裁判运行与有裁判运行可区分」的基线侧）：
  假 runner 直驱 `run_parsed_tasks`（不 inject judge）产出的 JSONL 事件序 =
  步边界集且无 judge_move 行——与 test_judge_moves_and_trace 的「有 judge_move」
  互为对照。非 GPU（世界纯同步操作 + 假 runner 零渲染）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

import test_task2_parsed_flow as parsed_flow  # noqa: E402
from e2e_trace import E2ETraceWriter  # noqa: E402
from judge_actions import JudgeAction, apply_judge_action, world_truth  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from sim_world_testkit import _grip_block  # noqa: E402

from embodied_agent.agent.tasks.assembly.report import StepOutcome  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from simulator.world.layout import default_world  # noqa: E402

# 用户裁决 2026-09-18：#1849 链新增 e2e 包整体不进 CI（含纯逻辑快测，与
# test_bj1_layout_rig 同口径；本地全量唯一验收，tests/AGENTS.md 登记）
pytestmark = pytest.mark.skipif(
    not webgl_available(),
    reason="用户裁决 2026-09-18：本 e2e 包（含纯逻辑快测）整体不进 CI，本地全量唯一验收口径",
)


def _load_events(path: Path) -> list[str]:
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines() if line]


def _rejected_payloads(path: Path) -> list[dict]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [r["payload"] for r in records if r["event"] == "judge_move" and "rejected" in r["payload"]]


@pytest.mark.asyncio
async def test_gripped_block_move_rejected(tmp_path: Path) -> None:
    """持有中（GRIPPED）方块搬运被拒：世界不动 + trace 明确 rejected 事件。"""
    world = default_world(seed=42, nine_blocks=True)
    blue = next(block for block in world.blocks if block.color.value == "blue")
    _grip_block(world, blue)  # 真实公开链：悬停直降 + grip() 引擎接触吸附
    assert world.toolhead.holding is blue and blue.state.value == "gripped", "持有构造失败（前置）"

    truth_before = world_truth(world)
    trace = E2ETraceWriter(tmp_path / "gripped.jsonl", run_id="gripped-reject", layout="default")
    try:
        moved = await apply_judge_action(
            JudgeAction("before_source_observation", "block", "blue", 0.0, 0.0, 0.0),
            world=world,
            trace=trace,
        )
    finally:
        await trace.close()
    assert moved is False, "GRIPPED 搬运不应移动"
    assert world_truth(world) == truth_before, "拒绝路径不得改变世界"
    rejected = _rejected_payloads(trace.path)
    assert len(rejected) == 1 and "gripped" in rejected[0]["rejected"], rejected


@pytest.mark.asyncio
async def test_holding_tray_move_rejected(tmp_path: Path) -> None:
    """持有中方块时移动托盘被拒：托盘位姿不动 + trace 明确 rejected 事件。"""
    world = default_world(seed=42, nine_blocks=True)
    blue = next(block for block in world.blocks if block.color.value == "blue")
    _grip_block(world, blue)
    assert world.toolhead.holding is blue, "持有构造失败（前置）"

    tray_before = (world.tray.x, world.tray.y, world.tray.yaw)
    trace = E2ETraceWriter(tmp_path / "holding.jsonl", run_id="holding-reject", layout="default")
    try:
        moved = await apply_judge_action(
            JudgeAction("before_target_observation", "tray", None, 0.29, -0.16, 0.0),
            world=world,
            trace=trace,
        )
    finally:
        await trace.close()
    assert moved is False, "持有中移托盘不应移动"
    assert (world.tray.x, world.tray.y, world.tray.yaw) == tray_before, "拒绝路径不得改变托盘位姿"
    rejected = _rejected_payloads(trace.path)
    assert len(rejected) == 1 and "拒绝移动托盘" in rejected[0]["rejected"], rejected


@pytest.mark.asyncio
async def test_no_judge_baseline_trace_has_no_judge_move(tmp_path: Path) -> None:
    """基线（无裁判）运行的事件序 = 步边界集且无 judge_move（#1852 验收基线侧）。

    假 runner 直驱真 harness `run_parsed_tasks`（不 inject judge / 不触 rig），
    与 test_judge_moves_and_trace 的「judge_move 在场」互为对照。
    """

    class _FakeRunner:
        async def execute_one(self, task, total, *, motion):
            return StepOutcome(
                status="completed",
                seq=task.seq,
                source_kind="block",
                source_color=task.block_color,
                target_kind=task.target_kind,
                target_color=task.target_color,
            )

    class _FakePriorBuilder:
        async def build(self, tasks, *, motion):
            return None

    class _FakeWorkspace:
        def reset_game(self):
            return None

    tasks = (
        AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="黄"),
        AssemblyTask(seq=2, block_color="青", target_kind="tray", target_color="橙"),
    )
    trace = E2ETraceWriter(tmp_path / "baseline.jsonl", run_id="baseline", layout="bj1-3")
    try:
        outcomes = await parsed_flow.run_parsed_tasks(
            _FakeRunner(),
            tasks,
            motion=None,
            workspace=_FakeWorkspace(),
            prior_builder=_FakePriorBuilder(),
            trace=trace,
        )
    finally:
        await trace.close()
    assert [o.seq for o in outcomes] == [1, 2]
    events = _load_events(trace.path)
    assert "judge_move" not in events, "无裁判运行不得出现 judge_move 事件"
    assert events == ["run_started"] + ["step_started", "step_finished"] * 2 + ["run_finished"], events
