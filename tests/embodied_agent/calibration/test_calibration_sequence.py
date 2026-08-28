# SPDX-License-Identifier: Apache-2.0
"""标定动作序列引擎单测（issue #672 期 3 PR-A）。

引擎无替身直接构造（L1 无 I/O）：fake 步骤只声明 done 语义与 ctx 显式字段读写，
覆盖推进/多点步逐次确认/跳过/不可跳过拒绝/游标守卫/序列聚合视图/缺省回退
（规范 §2.2 两条硬条款）与「删除步骤零改动」抽检语义。
"""

from __future__ import annotations

import pytest

from embodied_agent.calibration.sequence import (
    CalibrationStep,
    SequenceError,
    SequenceRunner,
)


class ProducerStep(CalibrationStep):
    """可选产出步：confirm 把产品写入 ctx 显式字段（流程状态显式传递，§2.2 条款 1）。"""

    id = "producer"
    label = "产出步"
    skippable = True

    async def confirm(self, ctx: dict, payload: dict | None = None) -> dict:
        ctx["product"] = 42
        return {"ok": True, "done": True}

    def view(self, ctx: dict) -> dict:
        return {"product": ctx.get("product")}


class ConsumerStep(CalibrationStep):
    """必需消费步：读 ctx 显式字段，产品缺失以缺省语义继续（§2.2 条款 2）。"""

    id = "consumer"
    label = "消费步"
    skippable = False

    async def confirm(self, ctx: dict, payload: dict | None = None) -> dict:
        return {"ok": True, "done": True, "seen": ctx.get("product", "default")}

    def view(self, ctx: dict) -> dict:
        return {"seen": ctx.get("product", "default")}


class MultiPointStep(CalibrationStep):
    """多点步（如扫点）：confirm 逐次推进，达总数才 done=True。"""

    id = "multi"
    label = "多点步"
    skippable = False

    def __init__(self, total: int = 3):
        self.total = total
        self.confirmed_count = 0

    async def confirm(self, ctx: dict, payload: dict | None = None) -> dict:
        self.confirmed_count += 1
        return {"ok": True, "done": self.confirmed_count >= self.total, "count": self.confirmed_count}

    def view(self, ctx: dict) -> dict:
        return {"count": self.confirmed_count, "total": self.total}


@pytest.mark.asyncio
async def test_confirm_advances_cursor_and_states():
    """confirm done=True 推进游标：前序 done、当前 active、后续 pending；全完成 current=None。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    result = await runner.confirm_step(ctx, "producer")
    assert result["done"] is True
    assert runner.current_id == "consumer"
    assert [(s["id"], s["state"]) for s in runner.view(ctx)["sequence"]] == [
        ("producer", "done"),
        ("consumer", "active"),
    ]
    await runner.confirm_step(ctx, "consumer")
    assert runner.completed is True
    assert runner.current is None
    assert runner.view(ctx)["current"] is None
    assert [s["state"] for s in runner.view(ctx)["sequence"]] == ["done", "done"]


@pytest.mark.asyncio
async def test_multi_point_step_advances_only_on_done():
    """多点步逐次 confirm：done=False 不推进，达总数一次推进。"""
    step = MultiPointStep(total=3)
    runner = SequenceRunner((step,))
    ctx: dict = {}
    first = await runner.confirm_step(ctx, "multi")
    assert first["done"] is False
    assert runner.current_id == "multi"  # 游标未动
    await runner.confirm_step(ctx, "multi")
    third = await runner.confirm_step(ctx, "multi")
    assert third["done"] is True
    assert runner.completed is True


@pytest.mark.asyncio
async def test_skip_optional_step_marks_skipped():
    """可选步 skip 推进并记 skipped 状态；下游以缺省语义继续（§2.2 条款 2）。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    result = await runner.skip_step(ctx, "producer")
    assert result["skipped"] is True
    assert runner.current_id == "consumer"
    consumed = await runner.confirm_step(ctx, "consumer")
    assert consumed["seen"] == "default"  # 产品缺失 → 缺省回退


@pytest.mark.asyncio
async def test_optional_step_product_flows_via_ctx():
    """可选步确认后产品经 ctx 显式字段流到下游（§2.2 条款 1 的正路径）。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    await runner.confirm_step(ctx, "producer")
    consumed = await runner.confirm_step(ctx, "consumer")
    assert consumed["seen"] == 42


@pytest.mark.asyncio
async def test_skip_required_step_rejected():
    """必需步（skippable=False）为当前步时 skip 拒绝且游标不动。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    await runner.confirm_step(ctx, "producer")
    with pytest.raises(SequenceError, match="不可跳过"):
        await runner.skip_step(ctx, "consumer")
    assert runner.current_id == "consumer"


@pytest.mark.asyncio
async def test_only_current_step_drivable():
    """游标守卫：非当前步骤 confirm/skip/prepare 拒绝；未知步骤 id 拒绝。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    with pytest.raises(SequenceError, match="当前步骤为 producer"):
        await runner.confirm_step(ctx, "consumer")
    with pytest.raises(SequenceError, match="当前步骤为 producer"):
        await runner.skip_step(ctx, "consumer")
    with pytest.raises(SequenceError, match="当前步骤为 producer"):
        await runner.prepare_step(ctx, "consumer")
    with pytest.raises(SequenceError, match="未知步骤"):
        await runner.confirm_step(ctx, "nonexistent")


@pytest.mark.asyncio
async def test_prepare_repeatable_without_advancing():
    """prepare 幂等可重复（如双触逐侧就位），不推进游标。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    ctx: dict = {}
    first = await runner.prepare_step(ctx, "producer")
    second = await runner.prepare_step(ctx, "producer")
    assert first["ok"] is True and second["ok"] is True
    assert runner.current_id == "producer"


def test_view_aggregate_shape():
    """聚合视图形状：{sequence: [{id, label, state}], current, view(当前步 view)}。"""
    runner = SequenceRunner((ProducerStep(), ConsumerStep()))
    aggregate = runner.view({})
    assert aggregate["current"] == "producer"
    assert aggregate["sequence"] == [
        {"id": "producer", "label": "产出步", "state": "active"},
        {"id": "consumer", "label": "消费步", "state": "pending"},
    ]
    assert aggregate["view"] == {"product": None}  # 当前步 view 投影


def test_sequence_validation_rejects_empty_and_duplicate_ids():
    """序列构造守卫：空序列 / id 重复拒绝。"""
    with pytest.raises(SequenceError, match="至少"):
        SequenceRunner(())
    with pytest.raises(SequenceError, match="重复"):
        SequenceRunner((ProducerStep(), ProducerStep()))


def test_removing_optional_step_keeps_others_unchanged():
    """「删除步骤零改动」语义（规范 §8 锚点 2 的引擎基座）：序列去掉可选产出步后，
    消费步实例零改动照常执行，读到的即缺省值。"""
    full = SequenceRunner((ProducerStep(), ConsumerStep()))
    reduced = SequenceRunner((ConsumerStep(),))
    consumer_full = full.steps[1]
    consumer_reduced = reduced.steps[0]
    assert consumer_full.id == consumer_reduced.id
    # 同一 ctx 语义：无产出步时消费步拿缺省；有产出步（确认后）拿产品
    ctx_reduced: dict = {}
    assert consumer_reduced.view(ctx_reduced) == {"seen": "default"}
