# SPDX-License-Identifier: Apache-2.0
"""BlockHeightService 唯一状态拥有者测试（issue #1340 H2）。

覆盖：模式冻结/pending 延迟生效、MANUAL/MULTIVIEW 无静默兜底、失效规则
（#1397：仅身份无法连续证明失效，同实例 moved/reappeared/occluded 保高）、
支撑面+块高动作换算、resolve_height 未知实例拒绝、快照不可变。
"""

from __future__ import annotations

from typing import get_args, get_type_hints

import pytest

from embodied_agent.agent.height.models import (
    HeightRecordState,
    HeightSourceMode,
)
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.models import ObservationTransition

from .height_testkit import (
    make_frame,
    make_instance,
    make_measurement,
    make_service,
    make_transition,
)


def _start_manual(tmp_path, heights_mm: dict) -> tuple[ManualHeightProfileStore, object]:
    """建档案、切 MANUAL、开会话、进入首步（公共前缀）。"""
    store, service = make_service(tmp_path)
    store.load()
    store.save(expected_revision=1, heights_mm=heights_mm)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    service.start_session("s1")
    return store, service


# ─── 会话生命周期与模式冻结 ───


def test_default_mode_multiview(tmp_path):
    _, service = make_service(tmp_path)
    snap = service.start_session("s1")
    assert snap.mode == HeightSourceMode.MULTIVIEW
    assert snap.manual_profile_revision == 1
    assert snap.records == ()
    assert snap.pending_mode is None


def test_start_session_freezes_profile_revision(tmp_path):
    store, service = make_service(tmp_path)
    service.start_session("s1")
    assert service.snapshot("s1").manual_profile_revision == 1
    # 会话执行中改配置不影响已冻结 revision 与档案
    store.save(expected_revision=1, heights_mm={"RED": 30.0})
    assert service.snapshot("s1").manual_profile_revision == 1
    step = service.begin_step(session_id="s1", step=1)
    assert step.manual_profile.revision == 1
    assert step.manual_profile.heights_mm == {}


def test_end_session_clears_state(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.end_session("s1")
    with pytest.raises(RuntimeError, match="不存在"):
        service.snapshot("s1")


def test_start_session_requires_previous_end(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    with pytest.raises(RuntimeError, match="尚未结束"):
        service.start_session("s2")


def test_mode_persists_across_sessions(tmp_path):
    _, service = make_service(tmp_path)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    service.start_session("s1")
    assert service.snapshot("s1").mode == HeightSourceMode.MANUAL
    service.end_session("s1")
    service.start_session("s2")
    assert service.snapshot("s2").mode == HeightSourceMode.MANUAL


class _CollectingGuiLogger:
    """AgentLogger.log 签名替身（log(module, action, data, level)）：收集条目不写盘。

    模拟 cli.py 组合根注入的 ``gui.logger.log``（AgentLogger.log 绑定方法），
    断言 service 不假定 logging.Logger.info（#1364 Standards-P1）。
    """

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str, str]] = []

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.entries.append((module, action, data, level))


def test_service_accepts_gui_logger_style_callable(tmp_path):
    """cli.py 组合根装配兼容（#1364 Standards-P1）：service 消费 AgentLogger.log
    风格的 callable（log(module, action, data, level)），不假定注入对象有 .info。

    生产 cli.py:692 以 ``log=gui.logger.log`` 装配，首个任务二 ``start_session``
    若仍走 logging.Logger 风格调用会直接 AttributeError——本测试锁住该装配协议。
    """
    store, _ = make_service(tmp_path)
    logger = _CollectingGuiLogger()
    service = BlockHeightService(store, log=logger.log)

    service.start_session("s1")
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    service.end_session("s1")

    modules = {m for m, _a, _d, _l in logger.entries}
    actions = [a for _m, a, _d, _l in logger.entries]
    assert modules == {"agent"}
    assert "height_session_start" in actions
    assert "height_mode_switch" in actions
    assert "height_session_end" in actions


# ─── 模式切换：空闲立即生效 / 步骤中 pending 延迟 ───


def test_request_mode_idle_applies_immediately(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    change = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    assert change.applied is True
    assert change.effective_step is None
    assert change.old_mode == HeightSourceMode.MULTIVIEW
    assert change.reason == "空闲立即生效"
    snap = service.snapshot("s1")
    assert snap.mode == HeightSourceMode.MANUAL
    assert snap.pending_mode is None


def test_request_mode_during_step_pending_deferred(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    change = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    assert change.applied is False
    assert change.effective_step == 2
    # 当前步骤仍用旧模式，pending 已登记
    snap = service.snapshot("s1")
    assert snap.mode == HeightSourceMode.MULTIVIEW
    assert snap.pending_mode == HeightSourceMode.MANUAL
    # 下一步 begin 时先应用 pending
    service.end_step(session_id="s1", step=1)
    step2 = service.begin_step(session_id="s1", step=2)
    assert step2.mode == HeightSourceMode.MANUAL
    assert service.snapshot("s1").pending_mode is None


def test_request_current_mode_cancels_pending(tmp_path):
    """空闲重申当前模式：取消待生效切换，旧 pending 不得在下一步意外生效（评审 Spec P2）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # pending=MANUAL
    service.end_step(session_id="s1", step=1)
    # 空闲改口重申当前模式 MULTIVIEW → 取消 pending
    change = service.request_mode(HeightSourceMode.MULTIVIEW, request_text="使用视觉高度")
    assert change.applied is True
    assert change.effective_step is None
    assert change.reason == "已取消待生效切换"
    assert service.snapshot("s1").pending_mode is None
    # 下一步 begin 不再应用旧 pending
    step2 = service.begin_step(session_id="s1", step=2)
    assert step2.mode == HeightSourceMode.MULTIVIEW


def test_request_mode_idle_applies_pending_target_immediately(tmp_path):
    """空闲重申待生效目标模式：立即生效并清除 pending（而非重复登记）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # pending=MANUAL
    service.end_step(session_id="s1", step=1)
    change = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    assert change.applied is True
    assert change.effective_step is None
    assert service.snapshot("s1").mode == HeightSourceMode.MANUAL
    assert service.snapshot("s1").pending_mode is None
    step2 = service.begin_step(session_id="s1", step=2)
    assert step2.mode == HeightSourceMode.MANUAL


def test_request_mode_session_id_filled(tmp_path):
    """HeightSourceChange 带 session_id：有会话时填入，无会话（进程级）为 None（评审 P3-④）。"""
    store, service = make_service(tmp_path)
    # 无会话：进程级空闲切换 → session_id 为 None
    change = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    assert change.session_id is None
    # 有会话：变更记录归属会话
    service.start_session("s1")
    change = service.request_mode(HeightSourceMode.MULTIVIEW, request_text="使用视觉高度")
    assert change.session_id == "s1"


def test_step_snapshot_frozen_during_step(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    step = service.begin_step(session_id="s1", step=1)
    # 步骤执行中后续失效不影响已冻结快照
    service.apply_transitions(session_id="s1", transitions=[make_transition(kind="ambiguous", instance_id="inst-1")])
    assert step.records[0].state == HeightRecordState.VALID
    assert step.mode == HeightSourceMode.MULTIVIEW


# ─── 无静默兜底：MULTIVIEW 只接受 VALID 记录 ───


def test_multiview_resolve_without_record_raises(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    step = service.begin_step(session_id="s1", step=1)
    with pytest.raises(ValueError, match="有效高度记录"):
        service.resolve_height(instance=make_instance(), step_snapshot=step)


def test_multiview_resolve_unresolved_record_not_fallback(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    service.end_step(session_id="s1", step=1)
    # 质量闸失败（UNRESOLVED）记录不能静默当有效用
    service.record_multiview(session_id="s1", measurement=make_measurement(quality_status="unresolved"))
    step = service.begin_step(session_id="s1", step=2)
    with pytest.raises(ValueError, match="有效高度记录"):
        service.resolve_height(instance=make_instance(), step_snapshot=step)


def test_multiview_resolve_valid_record(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement(height_m=0.032))
    step = service.begin_step(session_id="s1", step=1)
    resolved = service.resolve_height(instance=make_instance(), step_snapshot=step)
    assert resolved.height_m == pytest.approx(0.032)
    assert resolved.source == HeightSourceMode.MULTIVIEW
    assert resolved.source_revision == 1
    assert resolved.evidence_ids == ("ev-inst-1-1",)


def test_multiview_resolve_mismatched_instance_not_fallback(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement(instance_id="inst-1"))
    step = service.begin_step(session_id="s1", step=1)
    # 同色不同实例：不能按颜色兜底
    with pytest.raises(ValueError, match="有效高度记录"):
        service.resolve_height(instance=make_instance(instance_id="inst-2"), step_snapshot=step)


# ─── 无静默兜底：MANUAL 只接受已填人工值且必须先有唯一实例 ───


def test_manual_resolve_mm_to_m(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    resolved = service.resolve_height(instance=make_instance(color="RED"), step_snapshot=step)
    assert resolved.height_m == pytest.approx(0.030)  # mm → m
    assert resolved.source == HeightSourceMode.MANUAL
    assert resolved.source_revision == 2
    assert resolved.evidence_ids == ()


def test_manual_resolve_unfilled_color_raises(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    with pytest.raises(ValueError, match="未填写"):
        service.resolve_height(instance=make_instance(color="GREEN"), step_snapshot=step)


def test_manual_resolve_unknown_instance_rejected(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    # MANUAL 也先要当前唯一 instance_id：不能仅凭颜色解析
    with pytest.raises(ValueError, match="缺少 instance_id"):
        service.resolve_height(instance=make_instance(instance_id=""), step_snapshot=step)


# ─── MANUAL 逐实例消费登记（报告口径，#1362 P2） ───


def test_record_manual_consumption_registers_by_instance(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    resolved = service.resolve_height(instance=make_instance(color="RED"), step_snapshot=step)
    snap = service.record_manual_consumption(session_id="s1", resolved=resolved)
    assert len(snap.manual_consumptions) == 1
    consumption = snap.manual_consumptions[0]
    assert consumption.instance_id == "inst-1"
    assert consumption.color == "RED"
    assert consumption.height_m == pytest.approx(0.030)  # 人工值 mm → m
    assert consumption.source_revision == 2  # 人工配置 revision（start_session 冻结）


def test_record_manual_consumption_overwrites_same_instance(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    service.record_manual_consumption(
        session_id="s1",
        resolved=service.resolve_height(instance=make_instance(color="RED"), step_snapshot=step),
    )
    # 同一实例再次消费：按 instance_id 覆盖保留最后一次（报告「最终使用」口径）
    snap = service.record_manual_consumption(
        session_id="s1",
        resolved=service.resolve_height(instance=make_instance(), step_snapshot=step),
    )
    assert len(snap.manual_consumptions) == 1
    assert snap.manual_consumptions[0].instance_id == "inst-1"


def test_record_manual_consumption_rejects_multiview_source(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    step = service.begin_step(session_id="s1", step=1)
    resolved = service.resolve_height(instance=make_instance(), step_snapshot=step)
    assert resolved.source == HeightSourceMode.MULTIVIEW
    with pytest.raises(ValueError, match="只接受 MANUAL"):
        service.record_manual_consumption(session_id="s1", resolved=resolved)


def test_multiview_resolve_unknown_instance_rejected(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    step = service.begin_step(session_id="s1", step=1)
    with pytest.raises(ValueError, match="缺少 instance_id"):
        service.resolve_height(instance=make_instance(instance_id=""), step_snapshot=step)


# ─── 失效语义（#1397 收口）：仅身份无法连续证明失效；同实例移动/遮挡重现保高 ───


# ObservationTransition.kind 全词表由生产模型 Literal 派生（评审 T-P3-2）：
# 词表增删时本参数表自动跟随、逐 kind 测试自动变红（不再手抄九词）。
_ALL_TRANSITION_KINDS = get_args(get_type_hints(ObservationTransition)["kind"])


@pytest.mark.parametrize("kind", _ALL_TRANSITION_KINDS)
def test_transition_kinds_invalidate_or_keep(tmp_path, kind):
    """逐 kind 锁定失效词表：仅 ambiguous 置 INVALIDATED，其余全部保高（#1397）。

    ambiguous = 身份无法连续证明（可能多个轨迹，不能唯一关联）——唯一失效入口；
    moved/reappeared/occluded 是同一实例的轨迹连续性事件，物理块高与身份不变；
    capture_failed/board 事件与块高无关。instance 事件词表变更时本参数表即为
    观察口径（词表完备性显式覆盖，防止新 kind 被静默当成保高）。
    """
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    snap = service.apply_transitions(session_id="s1", transitions=[make_transition(kind=kind, instance_id="inst-1")])
    record = next(r for r in snap.records if r.instance_id == "inst-1")
    expected = HeightRecordState.INVALIDATED if kind == "ambiguous" else HeightRecordState.VALID
    assert record.state == expected
    assert record.invalidated_reason == (kind if kind == "ambiguous" else None)
    assert record.measurement_revision == 1  # 失效/保高都不产生新测量版本


@pytest.mark.parametrize("kind", ["moved", "reappeared", "occluded"])
def test_same_instance_continuity_keeps_record(tmp_path, kind):
    """同实例 moved/reappeared/occluded：保高、不换 instance_id、测量版本不变。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    snap = service.apply_transitions(session_id="s1", transitions=[make_transition(kind=kind, instance_id="inst-1")])
    assert len(snap.records) == 1
    record = snap.records[0]
    assert record.instance_id == "inst-1"
    assert record.state == HeightRecordState.VALID
    assert record.height_m == pytest.approx(0.030)
    assert record.measurement_revision == 1


def test_unknown_transition_kind_raises(tmp_path):
    """未知轨迹事件 kind：明确抛错，不静默按保高处理（new 词表须进显式集合）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    with pytest.raises(ValueError, match="未知轨迹事件 kind"):
        service.apply_transitions(
            session_id="s1", transitions=[make_transition(kind="instance_ended", instance_id="inst-1")]
        )


def test_ambiguous_invalidates_record(tmp_path):
    """身份无法连续证明（ambiguous 类）：置 INVALIDATED 并记录失效原因。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    snap = service.apply_transitions(
        session_id="s1", transitions=[make_transition(kind="ambiguous", instance_id="inst-1")]
    )
    record = next(r for r in snap.records if r.instance_id == "inst-1")
    assert record.state == HeightRecordState.INVALIDATED
    assert record.invalidated_reason == "ambiguous"


def test_invalidated_record_cannot_resolve(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    service.apply_transitions(session_id="s1", transitions=[make_transition(kind="ambiguous", instance_id="inst-1")])
    step = service.begin_step(session_id="s1", step=1)
    with pytest.raises(ValueError, match="有效高度记录"):
        service.resolve_height(instance=make_instance(), step_snapshot=step)


# ─── 动作高度唯一换算：支撑面接触高度 + 块高 ───


def test_bind_to_observation_support_plus_height(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement(height_m=0.032))
    step = service.begin_step(session_id="s1", step=1)
    inst = make_instance()
    resolved = service.resolve_height(instance=inst, step_snapshot=step)
    frame = make_frame()
    measurement = service.bind_to_observation(resolved=resolved, instance=inst, frame=frame, support_touch_z_m=0.050)
    assert measurement.top_contact_z_m == pytest.approx(0.050 + 0.032)
    assert measurement.height_m == pytest.approx(0.032)
    assert measurement.top_world_z_m is None
    assert measurement.bound_frame_id == "s1:1"
    assert measurement.quality.status == "valid"
    assert measurement.evidence_ids == ("ev-inst-1-1", "frame-1")
    assert measurement.bound_image_path == "img.jpg"


def test_bind_to_observation_manual_mode(tmp_path):
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    inst = make_instance(color="RED")
    resolved = service.resolve_height(instance=inst, step_snapshot=step)
    measurement = service.bind_to_observation(
        resolved=resolved, instance=inst, frame=make_frame(), support_touch_z_m=0.050
    )
    assert measurement.top_contact_z_m == pytest.approx(0.050 + 0.030)
    assert measurement.height_m == pytest.approx(0.030)


def test_bind_to_observation_mismatched_instance_raises(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    step = service.begin_step(session_id="s1", step=1)
    resolved = service.resolve_height(instance=make_instance(), step_snapshot=step)
    with pytest.raises(ValueError, match="不一致"):
        service.bind_to_observation(
            resolved=resolved,
            instance=make_instance(instance_id="inst-2"),
            frame=make_frame(),
            support_touch_z_m=0.050,
        )


# ─── 高度档案 revision（#1399 验收移交项：bind 绑定 + 当前查询） ───


def test_bind_to_observation_carries_height_revision_multiview(tmp_path):
    """bind_to_observation 把解析来源 revision（MULTIVIEW=记录 measurement_revision）
    绑定进测量（恢复目标组装校验用），与当前档案查询一致。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    step = service.begin_step(session_id="s1", step=1)
    inst = make_instance()
    resolved = service.resolve_height(instance=inst, step_snapshot=step)
    measurement = service.bind_to_observation(
        resolved=resolved, instance=inst, frame=make_frame(), support_touch_z_m=0.050
    )
    assert measurement.height_revision == resolved.source_revision == 1
    assert service.height_revision(session_id="s1", instance_id="inst-1") == 1


def test_height_revision_manual_returns_frozen_profile_revision(tmp_path):
    """MANUAL 模式无逐实例记录：height_revision 返回会话冻结人工档案 revision
    （start_session 冻结，配置后来修改不影响本局）。"""
    _store, service = _start_manual(tmp_path, {"RED": 30.0})
    step = service.begin_step(session_id="s1", step=1)
    inst = make_instance(color="RED")
    resolved = service.resolve_height(instance=inst, step_snapshot=step)
    measurement = service.bind_to_observation(
        resolved=resolved, instance=inst, frame=make_frame(), support_touch_z_m=0.050
    )
    assert measurement.height_revision == resolved.source_revision == 2  # 保存后 revision
    assert service.height_revision(session_id="s1", instance_id="inst-1") == 2


def test_height_revision_multiview_unknown_instance_none(tmp_path):
    """MULTIVIEW 缺档实例：height_revision 返回 None（档案不存在，调用方按
    not_recovered 收口，不得用旧高度释放）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    assert service.height_revision(session_id="s1", instance_id="inst-1") is None


# ─── 快照不可变 ───


def test_snapshot_records_immutable_value_copy(tmp_path):
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_multiview(session_id="s1", measurement=make_measurement())
    snap = service.snapshot("s1")
    assert isinstance(snap.records, tuple)
    with pytest.raises(Exception):
        snap.records[0].height_m = 0.0  # frozen dataclass：任何写入方式都失败
    # 快照是值拷贝：后续失效不影响已取快照
    service.apply_transitions(session_id="s1", transitions=[make_transition(kind="ambiguous", instance_id="inst-1")])
    assert snap.records[0].state == HeightRecordState.VALID
    assert service.snapshot("s1").records[0].state == HeightRecordState.INVALIDATED


# ─── 模式变更会话聚合（#1369）与补测/重建计数（#1374） ───


def test_source_changes_aggregated_in_session(tmp_path):
    """会话内连续 N 次模式切换 → snapshot.source_changes 长度 N 且顺序一致。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    c1 = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    c2 = service.request_mode(HeightSourceMode.MULTIVIEW, request_text="使用视觉高度")
    c3 = service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    snap = service.snapshot("s1")
    assert [c.requested_mode for c in snap.source_changes] == [
        HeightSourceMode.MANUAL,
        HeightSourceMode.MULTIVIEW,
        HeightSourceMode.MANUAL,
    ]
    # 聚合的就是 request_mode 返回值本身（追加序，无重复构造）
    assert [c.applied for c in snap.source_changes] == [c1.applied, c2.applied, c3.applied]
    assert snap.source_changes[0].session_id == "s1"


def test_source_changes_counts_mode_unchanged(tmp_path):
    """「模式未变化」的 request_mode 也计入（它是合法变更记录，#1340 §五.8）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
    service.request_mode(HeightSourceMode.MANUAL, request_text="重申人工高度")
    snap = service.snapshot("s1")
    assert len(snap.source_changes) == 2
    assert snap.source_changes[-1].reason == "模式未变化"
    assert snap.source_changes[-1].applied is True


def test_source_changes_includes_pending_and_cancel(tmp_path):
    """步骤中 pending、重申取消 pending、模式未变化全部计入（追加序）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # pending
    service.end_step(session_id="s1", step=1)
    service.request_mode(HeightSourceMode.MULTIVIEW, request_text="重申当前")  # 取消 pending
    service.request_mode(HeightSourceMode.MULTIVIEW, request_text="再重申")  # 模式未变化
    snap = service.snapshot("s1")
    assert [c.reason for c in snap.source_changes] == [
        "步骤执行中，切换在下一步前生效",
        "已取消待生效切换",
        "模式未变化",
    ]


def test_source_changes_counts_already_pending(tmp_path):
    """步骤中重复请求同一 pending 模式：第二次命中「已在待生效队列」，变更也计入（追加序）。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.begin_step(session_id="s1", step=1)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # 第一次：登记 pending
    change = service.request_mode(HeightSourceMode.MANUAL, request_text="再次请求人工高度")  # 第二次：已在待生效队列
    assert change.applied is False
    assert change.reason == "已在待生效队列"
    snap = service.snapshot("s1")
    assert snap.pending_mode == HeightSourceMode.MANUAL  # pending 不变
    assert [c.reason for c in snap.source_changes] == ["步骤执行中，切换在下一步前生效", "已在待生效队列"]


def test_source_changes_no_session_switch_not_aggregated(tmp_path):
    """无会话（进程级）切换不进任何会话快照；新会话清零聚合通道。"""
    _, service = make_service(tmp_path)
    service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # 进程级，无会话
    service.start_session("s1")
    assert service.snapshot("s1").source_changes == ()
    service.request_mode(HeightSourceMode.MULTIVIEW, request_text="使用视觉高度")
    assert len(service.snapshot("s1").source_changes) == 1
    service.end_session("s1")
    service.start_session("s2")
    assert service.snapshot("s2").source_changes == ()  # 新会话清零聚合通道


def test_record_remeasure_accumulates_both_kinds(tmp_path):
    """record_remeasure 双键各自累计：同实例多次补测 + 重建。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="remeasure")
    service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="remeasure")
    service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="rebuild")
    snap = service.snapshot("s1")
    assert len(snap.remeasure_counts) == 1
    entry = snap.remeasure_counts[0]
    assert entry.instance_id == "inst-1"
    assert entry.color == "RED"
    assert entry.remeasures == 2
    assert entry.rebuilds == 1


def test_record_remeasure_insert_order_per_instance(tmp_path):
    """不同实例计数按 instance_id 插入序，各自累计不串台。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="remeasure")
    service.record_remeasure(session_id="s1", instance_id="inst-2", color="GREEN", kind="rebuild")
    service.record_remeasure(session_id="s1", instance_id="inst-2", color="GREEN", kind="remeasure")
    snap = service.snapshot("s1")
    assert [c.instance_id for c in snap.remeasure_counts] == ["inst-1", "inst-2"]
    by_id = {c.instance_id: c for c in snap.remeasure_counts}
    assert by_id["inst-2"].remeasures == 1
    assert by_id["inst-2"].rebuilds == 1
    assert by_id["inst-2"].color == "GREEN"


def test_record_remeasure_requires_session(tmp_path):
    """无会话记录补测/重建计数：抛 RuntimeError（与 _require_session 一致）。"""
    _, service = make_service(tmp_path)
    with pytest.raises(RuntimeError, match="不存在"):
        service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="remeasure")


def test_record_remeasure_rejects_unknown_kind(tmp_path):
    """非法 kind 入口校验（W4h 评审 ST-04 附注）：显式 ValueError，不静默当作
    rebuild 累计。"""
    _, service = make_service(tmp_path)
    service.start_session("s1")
    with pytest.raises(ValueError, match="非法 kind"):
        service.record_remeasure(session_id="s1", instance_id="inst-1", color="RED", kind="reboot")
    # 校验失败不产生任何计数（快照不变，无半登记）
    assert service.snapshot("s1").remeasure_counts == ()
