# SPDX-License-Identifier: Apache-2.0
"""本局高度模式、档案、视觉记录、失效与步骤快照的唯一状态拥有者（issue #1340 H2）。

``BlockHeightService`` 拥有会话内全部高度状态：来源模式（进程级当前模式 +
会话 pending）、start_session 冻结的人工档案 revision、逐实例视觉记录、
MANUAL 逐实例消费登记（``record_manual_consumption``，任务报告口径）、
模式变更会话聚合（``request_mode`` 有会话时按追加序进 ``snapshot.source_changes``，
#1369 证据落盘）、补测/重建计数（``record_remeasure``，按 instance_id 累计进
``snapshot.remeasure_counts``，#1374 报告口径）、步骤边界与动作高度唯一换算
（``bind_to_observation``）。状态不放进
VisionService/AssemblyWorkspace/AppConfig 或任务对象私有字典。

来源两态互不静默兜底：MULTIVIEW 只接受同一 ``instance_id`` 的 VALID 视觉记录，
MANUAL 只接受该实例颜色对应已填人工值（毫米转米），任一缺失明确抛错。

``apply_transitions`` 直接消费 #1331 落地的 ``ObservationTransition``
（观察域事件契约，import 自 ``agent.observation.models``）。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from embodied_agent.agent.height.models import (
    BlockHeightRecord,
    HeightRecordState,
    HeightRemeasureCount,
    HeightSessionSnapshot,
    HeightSourceChange,
    HeightSourceMode,
    ManualHeightConsumption,
    ManualHeightProfile,
    ResolvedBlockHeight,
    StepHeightSnapshot,
    utc_now_iso,
)
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.observation.models import (
    BlockObservation,
    ObservationTransition,
)
from embodied_agent.robot.placement.math import free_top_z
from embodied_agent.vision.models import (
    BlockMeasurement,
    HeightQuality,
    ObservationSnapshot,
)

# ObservationTransition.kind 全集（agent/observation/models.py，Literal 九词）不含
# instance_ended——实例结束由 explorer.invalidate_instances 以 TrackState.ENDED 表达
# （不产事件）。失效判定（#1397）：仅身份无法连续证明（ambiguous 类）或测量质量
# 不通过（record_multiview 的 UNRESOLVED 登记）使记录失效；同一实例移动/遮挡重现/
# 采集失败不改变物理块高与实例身份，一律保高（measurement_revision 不变）。
# 两个显式集合覆盖全集，各自语义见 apply_transitions。
_INVALIDATING_TRANSITION_KINDS: frozenset[str] = frozenset({"ambiguous"})
_KEEPING_TRANSITION_KINDS: frozenset[str] = frozenset(
    {
        "new",
        "stable",
        "moved",
        "occluded",
        "reappeared",
        "board_moved",
        "board_inconsistent",
        "capture_failed",
    }
)
_TRANSITION_KIND_SET: frozenset[str] = _INVALIDATING_TRANSITION_KINDS | _KEEPING_TRANSITION_KINDS


def _log_module(module: str, action: str, message: str) -> None:
    """缺省日志出口（未注入 callable 时）：走模块 logging.Logger 的 info 级。

    与 builder/explorer 同口径——service 内部一律按 callable 风格
    ``self._log("agent", action, message)`` 打日志，不假定注入对象有
    ``.info`` 属性；cli.py 组合根注入 ``gui.logger.log``（AgentLogger.log
    签名兼容），独立使用/测试场景缺省回落到模块 logger（#1364 Standards-P1）。
    """
    logging.getLogger(__name__).info(message)


@dataclass
class _SessionState:
    """会话内部可变状态（唯一存放处；对外一律经不可变快照暴露）。"""

    session_id: str
    revision: int
    mode: HeightSourceMode
    manual_profile_revision: int
    manual_profile: ManualHeightProfile  # start_session 冻结的一次读取结果
    records: dict[str, BlockHeightRecord]
    manual_consumptions: dict[str, ManualHeightConsumption]  # MANUAL 逐实例消费登记（报告口径）
    pending_mode: HeightSourceMode | None
    active_step: int | None
    source_changes: list[HeightSourceChange]  # 本会话模式变更记录（追加序，#1369）
    remeasure_counts: dict[str, HeightRemeasureCount]  # 逐实例补测/重建计数（#1374）


def _valid_record_for(records: Sequence[BlockHeightRecord], instance_id: str) -> BlockHeightRecord | None:
    """按 instance_id 找 VALID 记录（MULTIVIEW 唯一接受口径，无静默兜底）。"""
    for record in records:
        if record.instance_id == instance_id and record.state == HeightRecordState.VALID:
            return record
    return None


class BlockHeightService:
    """高度领域唯一状态拥有者：会话生命周期、模式切换、视觉记录、失效与动作换算。"""

    def __init__(self, profile_store: ManualHeightProfileStore, *, log=None) -> None:
        self._profile_store = profile_store
        # 注入 callable 按 (module, action, message) 口径打日志（与 builder/explorer
        # 一致，兼容 AgentLogger.log）；缺省回落模块 logger（#1364 Standards-P1）
        self._log = log or _log_module
        # 进程当前模式，进程启动默认 MULTIVIEW（裁判可能替换同色方块）
        self._mode = HeightSourceMode.MULTIVIEW
        self._session: _SessionState | None = None
        self._measurement_revision = 0  # 视觉测量 revision 单调分配

    # ─── 会话生命周期 ───

    def start_session(self, session_id: str) -> HeightSessionSnapshot:
        """开启会话：读取一次人工档案并冻结 revision；配置文件后来修改不影响本局。

        新会话清零聚合通道（source_changes/remeasure_counts 从空开始，#1369/#1374）。
        """
        if self._session is not None:
            raise RuntimeError(f"上一会话 {self._session.session_id} 尚未结束，不能开启新会话")
        profile = self._profile_store.load()
        self._session = _SessionState(
            session_id=session_id,
            revision=1,
            mode=self._mode,
            manual_profile_revision=profile.revision,
            manual_profile=profile,
            records={},
            manual_consumptions={},
            pending_mode=None,
            active_step=None,
            source_changes=[],
            remeasure_counts={},
        )
        self._log(
            "agent",
            "height_session_start",
            f"高度会话开始 {session_id}（模式={self._mode}，人工档案 revision={profile.revision}）",
        )
        return self.snapshot(session_id)

    def end_session(self, session_id: str) -> None:
        """结束会话并丢弃全部会话状态（进程模式保留，跨会话沿用）。"""
        self._require_session(session_id)
        self._log("agent", "height_session_end", f"高度会话结束 {session_id}")
        self._session = None

    def snapshot(self, session_id: str) -> HeightSessionSnapshot:
        """当前会话快照（记录按 instance_id 插入序）。"""
        session = self._require_session(session_id)
        return HeightSessionSnapshot(
            session_id=session.session_id,
            revision=session.revision,
            mode=session.mode,
            manual_profile_revision=session.manual_profile_revision,
            records=tuple(session.records.values()),
            pending_mode=session.pending_mode,
            manual_consumptions=tuple(session.manual_consumptions.values()),
            source_changes=tuple(session.source_changes),
            remeasure_counts=tuple(session.remeasure_counts.values()),
        )

    # ─── 模式切换 ───

    def request_mode(
        self,
        mode: HeightSourceMode,
        *,
        request_text: str,
    ) -> HeightSourceChange:
        """请求切换来源模式：空闲立即生效；步骤执行中只写 pending，下一步生效。

        空闲时重申当前模式会取消未生效的 pending 切换（用户改口后旧目标不得在
        下一步意外生效）；请求其他模式则立即切换并清除 pending。

        有会话时每次构造出的变更（空闲立即生效/步骤中 pending/重申取消 pending/
        模式未变化）追加进本会话聚合通道（``snapshot.source_changes``，#1369）；
        无会话（进程级切换）无处聚合，不追加——session_id=None 的变更不落会话。
        """
        occurred_at = utc_now_iso()
        session_id = self._session.session_id if self._session is not None else None
        if self._session is None:
            old = self._mode
            if old == mode:
                change = HeightSourceChange(old, mode, True, None, request_text, "模式未变化", occurred_at, session_id)
                self._log("agent", "height_mode_ignored", f"高度模式请求忽略（无会话，模式未变化）: {request_text}")
                return change
            self._mode = mode
            change = HeightSourceChange(old, mode, True, None, request_text, "空闲立即生效", occurred_at, session_id)
            self._log("agent", "height_mode_switch", f"高度模式切换: {old} -> {mode}（{change.reason}）")
            return change
        session = self._session
        if session.active_step is not None:
            if session.pending_mode == mode:
                change = HeightSourceChange(
                    session.mode,
                    mode,
                    False,
                    session.active_step + 1,
                    request_text,
                    "已在待生效队列",
                    occurred_at,
                    session_id,
                )
                self._append_source_change(session, change)
                return change
            change = HeightSourceChange(
                session.mode,
                mode,
                False,
                session.active_step + 1,
                request_text,
                "步骤执行中，切换在下一步前生效",
                occurred_at,
                session_id,
            )
            self._session = replace(session, pending_mode=mode, source_changes=[*session.source_changes, change])
            self._log(
                "agent",
                "height_mode_pending",
                f"高度模式切换登记 pending: {session.mode} -> {mode}（步骤 {session.active_step} 后生效）",
            )
            return change
        old = session.mode
        if old == mode:
            if session.pending_mode is not None:
                # 用户改口重申当前模式：取消待生效切换，旧 pending 不得在下一步意外生效
                change = HeightSourceChange(
                    old, mode, True, None, request_text, "已取消待生效切换", occurred_at, session_id
                )
                self._session = replace(session, pending_mode=None, source_changes=[*session.source_changes, change])
                self._log(
                    "agent",
                    "height_mode_pending_cancelled",
                    f"高度模式重申当前模式，取消待生效切换: {mode}（{request_text}）",
                )
                return change
            change = HeightSourceChange(old, mode, True, None, request_text, "模式未变化", occurred_at, session_id)
            self._append_source_change(session, change)
            return change
        self._mode = mode
        change = HeightSourceChange(old, mode, True, None, request_text, "空闲立即生效", occurred_at, session_id)
        self._session = replace(
            session,
            mode=mode,
            pending_mode=None,
            revision=session.revision + 1,
            source_changes=[*session.source_changes, change],
        )
        self._log("agent", "height_mode_switch", f"高度模式切换: {old} -> {mode}（{change.reason}）")
        return change

    # ─── 步骤边界 ───

    def begin_step(self, *, session_id: str, step: int) -> StepHeightSnapshot:
        """步首：先应用 pending 模式，再冻结不可变 StepHeightSnapshot。

        步骤执行中所有高度解析只传本快照；执行中配置/模式变化不影响当前步骤。
        """
        session = self._require_session(session_id)
        if session.active_step is not None:
            raise RuntimeError(f"步骤 {session.active_step} 尚未结束，不能开启步骤 {step}")
        if session.pending_mode is not None:
            self._mode = session.pending_mode  # 与进程当前模式同步
            session = replace(session, mode=session.pending_mode, pending_mode=None, revision=session.revision + 1)
        self._session = replace(session, active_step=step)
        return StepHeightSnapshot(
            session_id=session.session_id,
            step=step,
            session_revision=session.revision,
            mode=session.mode,
            manual_profile=session.manual_profile,
            records=tuple(session.records.values()),
        )

    def end_step(self, *, session_id: str, step: int) -> HeightSessionSnapshot:
        """步尾：结束活动步骤，返回会话快照。"""
        session = self._require_session(session_id)
        if session.active_step != step:
            raise RuntimeError(f"步骤 {step} 与当前活动步骤 {session.active_step} 不一致")
        self._session = replace(session, active_step=None)
        return self.snapshot(session_id)

    # ─── 视觉记录 ───

    def record_multiview(
        self,
        *,
        session_id: str,
        measurement: BlockMeasurement,
    ) -> BlockHeightRecord:
        """登记一次多目测量结果：质量闸通过且 height_m 可用 → VALID，否则 UNRESOLVED。"""
        session = self._require_session(session_id)
        self._measurement_revision += 1
        state = (
            HeightRecordState.VALID
            if measurement.quality.status == "valid" and measurement.height_m is not None
            else HeightRecordState.UNRESOLVED
        )
        record = BlockHeightRecord(
            instance_id=measurement.instance_id,
            color=measurement.color,
            height_m=measurement.height_m,
            source="multiview",
            state=state,
            measurement_revision=self._measurement_revision,
            observed_top_contact_z_m=measurement.top_contact_z_m,
            quality=measurement.quality,
            evidence_ids=measurement.evidence_ids,
        )
        records = dict(session.records)
        records[measurement.instance_id] = record
        self._session = replace(session, records=records, revision=session.revision + 1)
        return record

    def apply_transitions(
        self,
        *,
        session_id: str,
        transitions: Sequence[ObservationTransition],
    ) -> HeightSessionSnapshot:
        """消费轨迹事件（#1397 失效规则收口）：仅身份无法连续证明时置 INVALIDATED。

        失效 kinds 只有 ``ambiguous``（同实例可能不同身份、无法唯一证明连续性，
        经带 instance_id 的歧义事件触发）。注意：现行观察域（association.py 的
        ``_ambiguous_transition``）产出的 ambiguous 事件 ``instance_id`` 恒为
        None，本分支在现行链上不可达——保留为契约防御（词表语义完整 + 未知
        kind 显式抛错），观察侧为歧义事件携带可回溯旧轨迹 ID 后立即生效；当前
        「身份无法连续证明」的生效路径 = builder 重观测换新实例重建（旧 ID 不再
        被引用）+ ``record_multiview`` 的 UNRESOLVED 登记（#1397 评审 S-P3-2）。
        moved/reappeared 是
        同一实例的轨迹连续性事件（association.py 唯一确认匹配复用轨迹 ID），
        物理块高与实例身份不变——保高、不换 instance_id、measurement_revision
        不变；occluded/capture_failed/board_moved/board_inconsistent 同样不使
        块高失效。测量质量不通过（UNRESOLVED 登记）由 ``record_multiview``
        表达，不在本方法内。kinds 必在失效/保高两集合之并集内，未知词表值
        明确抛错（不静默）。实例结束不产事件（explorer 以 TrackState.ENDED 表达，
        非 transition），不在此列。
        """
        session = self._require_session(session_id)
        records = dict(session.records)
        invalidated: list[str] = []
        for transition in transitions:
            if transition.kind not in _TRANSITION_KIND_SET:
                raise ValueError(f"未知轨迹事件 kind: {transition.kind!r}（高度服务只认识失效/保高词表）")
            if transition.kind not in _INVALIDATING_TRANSITION_KINDS:
                continue
            record = records.get(transition.instance_id)
            if record is None or record.state == HeightRecordState.INVALIDATED:
                continue
            records[transition.instance_id] = replace(
                record,
                state=HeightRecordState.INVALIDATED,
                invalidated_reason=transition.kind,
            )
            invalidated.append(transition.instance_id)
        if tuple(records.values()) == tuple(session.records.values()):
            return self.snapshot(session_id)
        self._session = replace(session, records=records, revision=session.revision + 1)
        if invalidated:
            self._log("agent", "height_record_invalidated", f"高度记录失效: {', '.join(invalidated)}")
        return self.snapshot(session_id)

    # ─── 解析与动作换算 ───

    def resolve_height(
        self,
        *,
        instance: BlockObservation,
        step_snapshot: StepHeightSnapshot,
    ) -> ResolvedBlockHeight:
        """按步骤冻结快照解析实例高度（米）：MANUAL 取已填人工值，MULTIVIEW 取 VALID 记录。

        两态互不静默兜底；MANUAL 也要求先有当前唯一 instance_id——未知实例不能
        仅凭颜色解析（人工值按颜色维护，但绑定必须经实例身份）。
        """
        if not instance.instance_id:
            raise ValueError("未知实例：缺少 instance_id，不能仅凭颜色解析高度")
        if step_snapshot.mode == HeightSourceMode.MANUAL:
            height_mm = step_snapshot.manual_profile.heights_mm.get(instance.color)
            if height_mm is None:
                raise ValueError(f"人工高度档案未填写 {instance.color}，MANUAL 模式无法解析")
            return ResolvedBlockHeight(
                instance_id=instance.instance_id,
                color=instance.color,
                height_m=height_mm / 1000.0,  # 人工值持久化单位 mm → 动作边界单位 m
                source=HeightSourceMode.MANUAL,
                source_revision=step_snapshot.manual_profile.revision,
                evidence_ids=(),
            )
        record = _valid_record_for(step_snapshot.records, instance.instance_id)
        if record is None or record.height_m is None:
            raise ValueError(f"MULTIVIEW 模式缺少实例 {instance.instance_id} 的当前有效高度记录（无静默兜底）")
        return ResolvedBlockHeight(
            instance_id=instance.instance_id,
            color=instance.color,
            height_m=record.height_m,
            source=HeightSourceMode.MULTIVIEW,
            source_revision=record.measurement_revision,
            evidence_ids=record.evidence_ids,
        )

    def record_manual_consumption(
        self,
        *,
        session_id: str,
        resolved: ResolvedBlockHeight,
    ) -> HeightSessionSnapshot:
        """登记一次人工高度实际消费（MANUAL 模式逐实例，报告口径 #1340 W6）。

        步骤执行中经 ``resolve_height`` 解析到已填人工值并绑定到实例后调用——
        MANUAL 全程无视觉记录，任务报告据此补全「每实例最终高度来源与
        revision」。按 instance_id 覆盖保留最后一次消费（同一实例被多步消费时
        以最终为准）；只接受 MANUAL 来源解析结果，其他来源 = 编程错误显式报错。
        """
        if resolved.source is not HeightSourceMode.MANUAL:
            raise ValueError(f"record_manual_consumption 只接受 MANUAL 来源解析结果，收到 {resolved.source}")
        session = self._require_session(session_id)
        consumptions = dict(session.manual_consumptions)
        consumptions[resolved.instance_id] = ManualHeightConsumption(
            instance_id=resolved.instance_id,
            color=resolved.color,
            height_m=resolved.height_m,
            source_revision=resolved.source_revision,
        )
        self._session = replace(session, manual_consumptions=consumptions, revision=session.revision + 1)
        return self.snapshot(session_id)

    def record_remeasure(
        self,
        *,
        session_id: str,
        instance_id: str,
        color: str,
        kind: Literal["remeasure", "rebuild"],
    ) -> None:
        """登记一次补测/重建计数（#1374 报告口径）。

        补测（remeasure）：缺档/失效实例经 ``ensure_instance`` 发起新测量计一次
        （builder 在真正进入测量分支时调用，未发起测量的路径不计）；重建（rebuild）：
        身份连续性失效后建立替代 canonical 实例并重新建档计一次（builder 换到新
        实例后调用，记在替代后的新实例名下）。按 instance_id 累加（无条目先建），
        与 ``record_manual_consumption`` 同款 dict 拷贝替换模式；无会话抛
        RuntimeError（与 ``_require_session`` 一致）。kind 只接受
        remeasure/rebuild，非法值入口即抛 ValueError（不静默当作 rebuild）。
        """
        if kind not in ("remeasure", "rebuild"):
            raise ValueError(f"record_remeasure 非法 kind: {kind!r}（只接受 remeasure/rebuild）")
        session = self._require_session(session_id)
        counts = dict(session.remeasure_counts)
        entry = counts.get(instance_id)
        if entry is None:
            entry = HeightRemeasureCount(instance_id=instance_id, color=color, remeasures=0, rebuilds=0)
        counts[instance_id] = replace(
            entry,
            remeasures=entry.remeasures + (1 if kind == "remeasure" else 0),
            rebuilds=entry.rebuilds + (1 if kind == "rebuild" else 0),
        )
        self._session = replace(session, remeasure_counts=counts, revision=session.revision + 1)

    def height_revision(self, *, session_id: str, instance_id: str) -> int | None:
        """当前实例高度档案 revision（#1399 验收移交项，公开只读查询）。

        MULTIVIEW 返回该实例当前 VALID 记录的 ``measurement_revision``（缺档/
        失效 = None）；MANUAL 返回会话冻结人工档案 revision（人工值按颜色维护、
        无逐实例记录，全部实例共享同一人工 revision）。消费方（step 恢复链）
        拿它与 ``PickOrigin.height_revision`` 比对——不一致 = 档案已重测/失效，
        旧高度不得用于恢复释放（不得在未知高度上释放）。
        """
        session = self._require_session(session_id)
        if session.mode is HeightSourceMode.MANUAL:
            return session.manual_profile_revision
        record = _valid_record_for(tuple(session.records.values()), instance_id)
        if record is None:
            return None
        return record.measurement_revision

    def bind_to_observation(
        self,
        *,
        resolved: ResolvedBlockHeight,
        instance: BlockObservation,
        frame: ObservationSnapshot,
        support_touch_z_m: float,
    ) -> BlockMeasurement:
        """动作高度唯一换算：顶面接触 Z = 支撑面接触高度 + 块自身高度（米）。

        自由块 support_touch_z_m=台面接触基准、槽内承载块=槽底接触基准——两个
        基准由调用方按 #1340 §二经 vision 侧 ``table_plane_touch_z()`` /
        ``slot_floor_touch_z()`` 取得后传入（本服务不持有相机存档）。人工模式
        不接触方块顶面，也不保存绝对顶面高度，顶面恒由支撑面+块高解算。
        公式消费 ``robot/placement/math.py::free_top_z`` 单点（#1397 评审
        S-P2-2：与组装目标同源、有限数值闸一致，禁止本处第二份加法实现）。
        """
        if resolved.instance_id != instance.instance_id:
            raise ValueError(f"解析结果实例 {resolved.instance_id} 与目标实例 {instance.instance_id} 不一致")
        height_m = resolved.height_m
        top_contact_z_m = free_top_z(support_touch_z_m, height_m)
        return BlockMeasurement(
            instance_id=instance.instance_id,
            color=instance.color,
            size_mm=instance.size_mm,
            top_contact_z_m=top_contact_z_m,
            top_world_z_m=None,
            height_m=height_m,
            bound_frame_id=f"{frame.session_id}:{frame.snapshot_revision}",
            quality=HeightQuality(status="valid"),
            evidence_ids=resolved.evidence_ids + frame.evidence_ids,
            xy_m=instance.center_xy_m,
            angle_deg=instance.angle_deg,
            capture_pose=frame.capture_pose,
            bound_image_path=frame.image_path,
            # 高度档案 revision（#1399）：解析结果的来源版本（MULTIVIEW=记录
            # measurement_revision、MANUAL=人工档案 revision）随测量一起绑定，
            # 供恢复目标组装校验「当前档案 revision 一致」（旧高度不得跨重测使用）
            height_revision=resolved.source_revision,
        )

    # ─── 内部 ───

    def _append_source_change(self, session: _SessionState, change: HeightSourceChange) -> None:
        """把一次模式变更记录追加进会话聚合通道（#1369，只经有会话分支调用）。"""
        self._session = replace(session, source_changes=[*session.source_changes, change])

    def _require_session(self, session_id: str) -> _SessionState:
        if self._session is None:
            raise RuntimeError(f"会话 {session_id} 不存在：请先 start_session")
        if self._session.session_id != session_id:
            raise RuntimeError(f"会话 {session_id} 不存在：当前会话是 {self._session.session_id}")
        return self._session


__all__ = ["BlockHeightService"]
