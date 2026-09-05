# SPDX-License-Identifier: Apache-2.0
"""BlockHeightCatalogBuilder 开局建档与按需补测测试（issue #1340 H4 / #1361）。

覆盖验收场景：九色部分可见（只建档可见实例，不虚构）、单块失败不连坐、身份
无法连续证明（ambiguous）轨迹事件使旧记录失效 + 新实例重新建档（survey 快照
路径与测量中 inconsistent 重观测路径；同实例 moved/reappeared 保高不失效，
#1397）、新会话清空旧高度、ensure_instance 按需补测（已有有效档案不重复
多目/失效重建/找不到实例明确报错）、重观测次数耗尽进 unresolved。

fake 只伪造 I/O 边界（explorer 快照回放、multiview 结果回放、vision 图像阶段
记录）；会话状态断言全部走 BlockHeightService 公开快照接口。
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from embodied_agent.agent.context import CancellationGuard
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.models import HeightRecordState
from embodied_agent.agent.observation.models import ExplorationSnapshot
from embodied_agent.agent.observation.sites import ObservationSiteStore
from robot_protocol.block_specs import top_size_mm_for

from .height_testkit import make_instance, make_measurement, make_service, make_transition


class FakeVision:
    """视觉替身：只记录 image_stage 上下文（image_stage_scope 展示缝），无其他 I/O。"""

    def __init__(self) -> None:
        self.stages: list = []

    @contextmanager
    def image_stage(self, stage):
        self.stages.append(stage)
        yield


class FakeExplorer:
    """ObservationExplorer I/O 替身：survey/observe_at_current 按脚本回放快照。"""

    def __init__(self) -> None:
        self.survey_queue: list[ExplorationSnapshot] = []
        self.observe_queue: list[ExplorationSnapshot] = []
        self.snapshot_result: ExplorationSnapshot | None = None
        self.survey_calls: list[dict] = []
        self.observe_calls: list[dict] = []

    def snapshot(self, session_id: str) -> ExplorationSnapshot | None:
        return self.snapshot_result

    async def survey(self, *, session_id, required_role, stage, motion) -> ExplorationSnapshot:
        self.survey_calls.append({"session_id": session_id, "required_role": required_role, "stage": stage})
        snap = self.survey_queue.pop(0) if self.survey_queue else self.snapshot_result
        self.snapshot_result = snap
        return snap

    async def observe_at_current(self, *, site, stage, session_id, roles) -> ExplorationSnapshot:
        self.observe_calls.append({"site": site, "stage": stage, "session_id": session_id, "roles": roles})
        snap = self.observe_queue.pop(0) if self.observe_queue else self.snapshot_result
        self.snapshot_result = snap
        return snap


class FakeMultiview:
    """MultiViewHeightMeasurement I/O 替身：按 FIFO 队列回放质量状态，记录请求实例。"""

    def __init__(self) -> None:
        self._queue: list[tuple[str, float | None]] = []
        self.calls: list = []

    def enqueue(self, status: str, height_m: float | None = None) -> None:
        self._queue.append((status, height_m))

    async def measure_instance(self, *, instance, waypoint, stations, motion, exclude_near=()):
        self.calls.append(instance)
        status, height_m = self._queue.pop(0) if self._queue else ("valid", 0.030)
        return make_measurement(
            instance_id=instance.instance_id,
            color=instance.color,
            size_mm=instance.size_mm,
            height_m=height_m,
            quality_status=status,
        )


def make_snapshot(*, session_id: str = "s1", blocks=(), transitions=()) -> ExplorationSnapshot:
    """最小探索快照（测试数据单一事实源；实体/轨迹够公开查询即可）。"""
    return ExplorationSnapshot(
        session_id=session_id,
        revision=1,
        regions=(),
        observations=(),
        entities=tuple(blocks),
        relations=(),
        failures=(),
        tracks=(),
        transitions=tuple(transitions),
    )


def make_builder(tmp_path, explorer, multiview, **overrides):
    """装配 builder：真实 Service/ProfileStore/SiteStore + 替身协作对象。

    默认 multiview_motion_factory 为恒等（替身多目不校验端口）；测试覆盖运动
    适配接线时显式注入记录型 factory。
    """
    sites = ObservationSiteStore(tmp_path / "assembly" / "observation_sites.json")
    _store, heights = make_service(tmp_path)
    log_lines: list = []

    def _log(domain, event, message):
        log_lines.append((domain, event, message))

    kwargs = {
        "explorer": explorer,
        "multiview": multiview,
        "heights": heights,
        "vision": FakeVision(),
        "sites": sites,
        "cancel": CancellationGuard(),
        "log": _log,
        "multiview_motion_factory": lambda motion: motion,
    }
    kwargs.update(overrides)
    return BlockHeightCatalogBuilder(**kwargs), heights


# ─── 开局建档：九色部分可见 ───


@pytest.mark.asyncio
async def test_partial_visible_builds_only_seen_instances(tmp_path):
    """九色部分可见：只建档可见实例，不按颜色列表虚构九个实例。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(
        make_snapshot(
            blocks=(
                make_instance(instance_id="b1", color="RED"),
                make_instance(instance_id="b2", color="GREEN"),
                make_instance(instance_id="b3", color="CYAN"),
                make_instance(instance_id="b4", color="PINK"),
            )
        )
    )
    multiview = FakeMultiview()
    for _ in range(4):
        multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")

    report = await builder.build(session_id="s1", motion=object())

    assert report.session_id == "s1"
    assert report.attempted_instance_ids == ("b1", "b2", "b3", "b4")
    assert report.valid_instance_ids == ("b1", "b2", "b3", "b4")
    assert report.unresolved_instance_ids == ()
    assert len(report.evidence_ids) == 4
    snap = heights.snapshot("s1")
    assert {record.instance_id for record in snap.records} == {"b1", "b2", "b3", "b4"}
    assert all(record.state == HeightRecordState.VALID for record in snap.records)
    # survey 口径：block_area 角色 + height_catalog 阶段；不可见颜色不进测量队列
    assert explorer.survey_calls[0]["required_role"] == "block_area"
    assert explorer.survey_calls[0]["stage"] == "height_catalog"
    assert len(multiview.calls) == 4


# ─── 开局建档：单块失败不连坐 ───


@pytest.mark.asyncio
async def test_single_block_failure_does_not_block_others(tmp_path):
    """单块失败只进 unresolved 清单，其余实例照常建档。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(
        make_snapshot(
            blocks=(
                make_instance(instance_id="b1", color="RED"),
                make_instance(instance_id="b2", color="GREEN"),
                make_instance(instance_id="b3", color="BLUE"),
            )
        )
    )
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)  # b1 建档
    multiview.enqueue("unresolved", None)  # b2 多目失败次数达上限
    multiview.enqueue("valid", 0.031)  # b3 建档
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")

    report = await builder.build(session_id="s1", motion=object())

    assert report.attempted_instance_ids == ("b1", "b2", "b3")
    assert report.valid_instance_ids == ("b1", "b3")
    assert report.unresolved_instance_ids == ("b2",)
    states = {record.instance_id: record.state for record in heights.snapshot("s1").records}
    assert states["b1"] == HeightRecordState.VALID
    assert states["b2"] == HeightRecordState.UNRESOLVED
    assert states["b3"] == HeightRecordState.VALID
    assert len(multiview.calls) == 3  # b2 失败只终止自身，不连坐其余


# ─── 失效联动：survey 快照轨迹事件 → 旧记录失效 + 新实例建档 ───


@pytest.mark.asyncio
async def test_ambiguous_transition_invalidates_old_and_builds_new(tmp_path):
    """同会话重扫时 survey 快照携带歧义事件：身份无法连续证明的旧记录失效，
    新实例重新建档（同实例 moved/reappeared 保高，#1397）。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)  # 首次建档 b1
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")

    report1 = await builder.build(session_id="s1", motion=object())
    assert report1.valid_instance_ids == ("b1",)

    # 重扫：b1b 无法与任何轨迹唯一关联（歧义）+ 新实例建档
    explorer.survey_queue.append(
        make_snapshot(
            blocks=(make_instance(instance_id="b1b", color="RED"),),
            transitions=(make_transition("ambiguous", "b1"), make_transition("new", "b1b")),
        )
    )
    multiview.enqueue("valid", 0.030)
    report2 = await builder.build(session_id="s1", motion=object())

    assert report2.valid_instance_ids == ("b1b",)
    by_id = {record.instance_id: record for record in heights.snapshot("s1").records}
    assert by_id["b1"].state == HeightRecordState.INVALIDATED
    assert by_id["b1"].invalidated_reason == "ambiguous"
    assert by_id["b1b"].state == HeightRecordState.VALID
    assert by_id["b1b"].color == "RED"


# ─── 失效联动：测量中 inconsistent → 重观测换新实例建档 ───


@pytest.mark.asyncio
async def test_inconsistent_measurement_recovers_with_new_instance(tmp_path):
    """测量中发现身份/静止问题（inconsistent）：重观测消费歧义事件，新实例
    重新建档（同实例 moved 保高由 service 层锁定，此处锁换实例重建路径）。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)  # 首次建档 b1
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())

    # 重扫：survey 仍见 b1，测量时静止/身份检查发现移动 → inconsistent
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    explorer.observe_queue.append(
        make_snapshot(
            blocks=(make_instance(instance_id="b1b", color="RED"),),
            transitions=(make_transition("ambiguous", "b1"), make_transition("new", "b1b")),
        )
    )
    multiview.enqueue("inconsistent", None)
    multiview.enqueue("valid", 0.030)  # 新实例 b1b 建档

    report = await builder.build(session_id="s1", motion=object())

    assert report.valid_instance_ids == ("b1b",)
    assert len(explorer.observe_calls) == 1
    by_id = {record.instance_id: record for record in heights.snapshot("s1").records}
    assert by_id["b1"].state == HeightRecordState.INVALIDATED
    assert by_id["b1"].invalidated_reason == "ambiguous"
    assert by_id["b1b"].state == HeightRecordState.VALID


@pytest.mark.asyncio
async def test_inconsistent_recovery_exhausted_marks_unresolved(tmp_path):
    """重观测次数耗尽且无新实例：本实例进 unresolved，不连坐其余。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(
        make_snapshot(
            blocks=(
                make_instance(instance_id="b1", color="RED"),
                make_instance(instance_id="b2", color="GREEN"),
            )
        )
    )
    multiview = FakeMultiview()
    # b1 初始测量 + 3 次重观测全部 inconsistent（重观测后仍唯一同色，只是测不稳）
    for _ in range(4):
        multiview.enqueue("inconsistent", None)
    multiview.enqueue("valid", 0.030)  # b2 正常建档
    builder, heights = make_builder(tmp_path, explorer, multiview, max_reobserve_attempts=3)
    heights.start_session("s1")

    report = await builder.build(session_id="s1", motion=object())

    assert report.attempted_instance_ids == ("b1", "b2")
    assert report.valid_instance_ids == ("b2",)
    assert report.unresolved_instance_ids == ("b1",)
    assert len(explorer.observe_calls) == 3  # 恰重观测 3 次后放弃
    assert len(multiview.calls) == 5  # b1 四连测失败 + b2 建档
    # 重观测后仍返回同 id b1（轨迹未断，普通重观测/测不稳场景）：身份未改变，
    # 不构成重建，rebuild 计数为 0（#1374/#1339-W4 评审 SP-01）
    assert heights.snapshot("s1").remeasure_counts == ()


@pytest.mark.asyncio
async def test_same_instance_reobserve_no_rebuild_count(tmp_path):
    """inconsistent 后重观测仍同实例（无 moved 事件、轨迹未断）：同实例续测不计数。

    锁定评审 SP-01 口径：``_replacement_instance`` 同色唯一候选可能是同 id 实例
    （短暂遮挡/静止检查失败后轨迹未断），此时未发生身份连续性失效，rebuild=0。
    """
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("inconsistent", None)  # b1 第一次测量静止/身份检查失败
    multiview.enqueue("valid", 0.030)  # 重观测后仍同 id b1，续测成功
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")

    report = await builder.build(session_id="s1", motion=object())

    assert report.valid_instance_ids == ("b1",)
    assert len(explorer.observe_calls) == 1
    assert heights.snapshot("s1").remeasure_counts == ()  # 同实例续测不计数（普通重观测）


# ─── 新会话清空旧高度 ───


@pytest.mark.asyncio
async def test_new_session_clears_old_heights(tmp_path):
    """新会话清空旧高度：end_session→start_session 后建档只含新会话实例。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    assert len(heights.snapshot("s1").records) == 1

    heights.end_session("s1")
    heights.start_session("s2")
    explorer.survey_queue.append(
        make_snapshot(session_id="s2", blocks=(make_instance(instance_id="b2", color="GREEN"),))
    )
    multiview.enqueue("valid", 0.032)
    report = await builder.build(session_id="s2", motion=object())

    assert report.valid_instance_ids == ("b2",)
    snap = heights.snapshot("s2")
    assert {record.instance_id for record in snap.records} == {"b2"}
    assert snap.records[0].color == "GREEN"
    assert snap.records[0].height_m == pytest.approx(0.032)


# ─── 按需补测：ensure_instance ───


@pytest.mark.asyncio
async def test_ensure_instance_skips_existing_valid_record(tmp_path):
    """已有当前有效视觉档案：补测直接返回，不重复多目。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    assert len(multiview.calls) == 1

    record = await builder.ensure_instance(session_id="s1", instance_id="b1", motion=object())

    assert record.instance_id == "b1"
    assert record.state == HeightRecordState.VALID
    assert len(multiview.calls) == 1  # 未触发新测量


@pytest.mark.asyncio
async def test_ensure_instance_rebuilds_invalidated_record(tmp_path):
    """失效记录（身份无法连续证明）在抓取前补测重建为 VALID。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    # 模拟身份歧义使旧记录失效：消费 ambiguous 轨迹事件（生产由观察链产出）
    heights.apply_transitions(session_id="s1", transitions=[make_transition("ambiguous", "b1")])
    assert heights.snapshot("s1").records[0].state == HeightRecordState.INVALIDATED
    # 观察链当前快照仍有 b1（位置已更新），补测重建
    explorer.snapshot_result = make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),))
    multiview.enqueue("valid", 0.031)

    record = await builder.ensure_instance(session_id="s1", instance_id="b1", motion=object())

    assert record.state == HeightRecordState.VALID
    assert record.height_m == pytest.approx(0.031)
    assert len(multiview.calls) == 2


@pytest.mark.asyncio
async def test_ensure_instance_raises_when_instance_not_found(tmp_path):
    """观察链（含重观测）找不到目标实例：明确报错，不静默降级。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    explorer.snapshot_result = make_snapshot(blocks=())
    explorer.observe_queue.append(make_snapshot(blocks=()))

    with pytest.raises(ValueError, match="找不到实例"):
        await builder.ensure_instance(session_id="s1", instance_id="b2", motion=object())


# ─── 补测/重建计数（#1374） ───


@pytest.mark.asyncio
async def test_ensure_instance_missing_record_counts_remeasure(tmp_path):
    """缺档/失效实例 ensure_instance 发起测量：计 1 次补测。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    # 模拟身份歧义使旧记录失效（无替代档案）
    heights.apply_transitions(session_id="s1", transitions=[make_transition("ambiguous", "b1")])
    explorer.snapshot_result = make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),))
    multiview.enqueue("valid", 0.031)

    record = await builder.ensure_instance(session_id="s1", instance_id="b1", motion=object())

    assert record.state == HeightRecordState.VALID
    snap = heights.snapshot("s1")
    assert len(snap.remeasure_counts) == 1
    entry = snap.remeasure_counts[0]
    assert entry.instance_id == "b1"
    assert entry.color == "RED"
    assert entry.remeasures == 1
    assert entry.rebuilds == 0


@pytest.mark.asyncio
async def test_rebuild_counted_on_replacement_instance(tmp_path):
    """身份连续性失效换新实例重建：计 1 次重建，记在新实例名下。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("inconsistent", None)  # b1 身份/静止失败
    explorer.observe_queue.append(
        make_snapshot(
            blocks=(make_instance(instance_id="b1b", color="RED"),),
            transitions=(make_transition("ambiguous", "b1"), make_transition("new", "b1b")),
        )
    )
    multiview.enqueue("valid", 0.030)  # b1b 重新建档
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")

    report = await builder.build(session_id="s1", motion=object())

    assert report.valid_instance_ids == ("b1b",)
    snap = heights.snapshot("s1")
    by_id = {c.instance_id: c for c in snap.remeasure_counts}
    assert by_id["b1b"].rebuilds == 1  # 记在替代后的新实例名下
    assert by_id["b1b"].color == "RED"
    assert "b1" not in by_id  # 重建不记在旧实例名下


@pytest.mark.asyncio
async def test_ensure_instance_existing_valid_no_count(tmp_path):
    """已有 VALID 档案的 ensure_instance：不计补测/重建任何数。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())

    await builder.ensure_instance(session_id="s1", instance_id="b1", motion=object())

    assert heights.snapshot("s1").remeasure_counts == ()


@pytest.mark.asyncio
async def test_ensure_instance_missing_instance_no_count(tmp_path):
    """ensure_instance 观察链找不到实例（ValueError 路径，未发起测量）：不计补测。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())
    explorer.snapshot_result = make_snapshot(blocks=())
    explorer.observe_queue.append(make_snapshot(blocks=()))

    with pytest.raises(ValueError, match="找不到实例"):
        await builder.ensure_instance(session_id="s1", instance_id="b2", motion=object())

    assert heights.snapshot("s1").remeasure_counts == ()


# ─── 消歧探测：probe_candidate_top（#1339 W4 决议七：多目只解决当前候选身份） ───


@pytest.mark.asyncio
async def test_probe_candidate_top_returns_measurement_without_records(tmp_path):
    """消歧探测成功返回测量：候选旁临时 MeasurableInstance（probe: 前缀、候选
    位置/颜色/规格）+ 不写高度服务记录、不计补测/重建（一次性判别测量，不覆盖
    稳定高度档案——决议八）。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())

    measurement = await builder.probe_candidate_top(
        session_id="s1", color="RED", center_xy_m=(0.10, 0.20), motion=object()
    )

    assert measurement is not None
    assert measurement.quality.status == "valid"
    assert measurement.instance_id.startswith("probe:")
    probe_call = multiview.calls[-1]
    assert probe_call.color == "RED"
    assert probe_call.center_xy_m == (0.10, 0.20)
    assert probe_call.size_mm == top_size_mm_for("RED")
    assert probe_call.instance_id.startswith("probe:")
    # 不写 service 记录/不计数：快照 records 与 remeasure_counts 不变
    snap = heights.snapshot("s1")
    assert [record.instance_id for record in snap.records] == ["b1"]
    assert snap.remeasure_counts == ()


@pytest.mark.asyncio
async def test_probe_candidate_top_failure_returns_none(tmp_path):
    """探测失败（多目质量闸不过/失败次数达上限）→ 返回 None：调用方按 unresolved
    处理，builder 不重试不兜底、不写任何记录。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    builder, heights = make_builder(tmp_path, explorer, multiview)
    heights.start_session("s1")
    await builder.build(session_id="s1", motion=object())

    multiview.enqueue("unresolved", None)
    measurement = await builder.probe_candidate_top(
        session_id="s1", color="RED", center_xy_m=(0.10, 0.20), motion=object()
    )

    assert measurement is None
    snap = heights.snapshot("s1")
    assert [record.instance_id for record in snap.records] == ["b1"]
    assert snap.records[0].state == HeightRecordState.VALID  # 探测失败不影响既有档案
    assert snap.remeasure_counts == ()


# ─── 编排接线：运动适配工厂与图像展示阶段 ───


@pytest.mark.asyncio
async def test_measurement_uses_injected_motion_factory_and_image_stage(tmp_path):
    """构造注入的 multiview_motion_factory 与 block_locate 图像展示阶段生效。"""
    explorer = FakeExplorer()
    explorer.survey_queue.append(make_snapshot(blocks=(make_instance(instance_id="b1", color="RED"),)))
    multiview = FakeMultiview()
    multiview.enqueue("valid", 0.030)
    motion_sent: list = []
    vision = FakeVision()
    builder, heights = make_builder(
        tmp_path,
        explorer,
        multiview,
        vision=vision,
        multiview_motion_factory=lambda motion: motion_sent.append(motion) or motion,
    )
    heights.start_session("s1")

    await builder.build(session_id="s1", motion=object())

    assert len(motion_sent) == 1
    assert multiview.calls[0].instance_id == "b1"
    assert len(vision.stages) == 1
    assert vision.stages[0].kind == "block_locate"
    assert vision.stages[0].color == "红"
