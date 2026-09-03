# SPDX-License-Identifier: Apache-2.0
"""运行时区域探索唯一 I/O 编排者（issue #1333 方案 §2 + 模块级 grilling 6/7 v2 决议
+ issue #1331 W4 会话实例轨迹）。

探索入口：
- ``discover``：按优先级遍历观察点（移动 → 采帧 → 空帧原地复拍一次 → 单帧评估），
  找到一个可确认语义区即返回；按语义角色会话累计失败计数（默认上限
  ``failure_limit``=3，移动耗时不算失败）；
- ``survey``：遍历该角色**全部**有效观察点并依靠全局关联合并同一物理实体
  （供 #1340 开局扫描全部方块）；失败只统计真正失败（采集链路异常），不把
  正常移动/遮挡/耗时计为失败；
- ``observe_at_current``：读当前位姿采一帧并走完整观察管线（采帧 → workspace
  导出 context → 候选归类（板先）→ 全局关联 → workspace 提交 → 更新轨迹 →
  发布不可变快照），供单步链路与 survey 复用；
- ``capture_at_current``：保留为「只采原始帧」低层入口（不移动、不评估、不发布）；
- ``invalidate``：区域级失效（只在会话重置/世界系不可信时调用，非单步恢复手段）；
- ``invalidate_instances``：局部实例失效——只结束指定轨迹，不清空无关区域/实例；
- ``snapshot``：当前会话最后发布的探索快照查询（session 不符返回 None）。

会话生命周期：一局一个 session_id（任务二 start() 生成）；``discover``/``survey``
传入**新的** session_id 即隐式重置全部探索状态（含实例轨迹与事件历史）。revision
从 1 起单调递增，每次采图（含空帧复拍与 capture_at_current/observe_at_current）
与每次快照发布（discover/survey/observe 各出口/invalidate*）各消耗一个，
帧与快照共享同一递增序列。

实例轨迹（issue #1331 W4）：``_tracks: dict[str, BlockTrack]`` 持有会话内临时
实例轨迹，每帧经 ``associate_block_candidates`` 全局一对一关联推进；固连实例
（workspace 已确认 CONFIRMED 关系）在首帧观测前以基线槽位板基准坐标建立种子
轨迹，保证槽上方块候选关联延续固连实例 ID。``_transition_history`` 累计会话内
事件历史（快照只携带本帧事件元组）。

workspace 提交（issue #1331 §八）：本票在 A3 原子入口（``apply_observation_transitions``，
#1357）落地前，临时调用现有公开写方法实现等价提交（板移动 → commit_board_follow、
明确独立移动的已固连方块 → mark_relation_anomalous）；不得新增第二套写路径。

快照 ``relations`` 恒空 tuple：方块-槽位固连关系唯一事实源在 workspace aggregate，
快照不镜像。六槽色口径直接复用 ``assessment.TRAY_SLOT_COLORS``（其自
``robot_protocol.colors.ZH_TO_EN`` 派生——九色减纯块色，bootstrap 实体集与场景
归类共用同一集合，不另建第二份）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from embodied_agent.agent.observation.assessment import (
    MATCHED_SLOT_SOURCES,
    TRAY_SLOT_COLORS,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    classify_scene_candidates,
    finalize_scene_classification,
)
from embodied_agent.agent.observation.association import associate_block_candidates
from embodied_agent.agent.observation.models import (
    BlockObservation,
    BlockTrack,
    ExplorationFailure,
    ExplorationSnapshot,
    ObservationTransition,
    RegionStatus,
    RelationState,
    SemanticRegionBinding,
    TrackState,
)
from embodied_agent.agent.observation.sites import ObservationSiteStore, eligible_waypoints
from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.robot.service import RobotService
from embodied_agent.vision.models import (
    ObservationSite,
    ObservationSnapshot,
    TraySlotObservation,
)
from embodied_agent.vision.service import VisionService
from robot_protocol.block_specs import top_size_mm_for

if TYPE_CHECKING:
    # 协作取消守卫经构造注入（鸭子型 checkpoint）；运行时 import 会经 context →
    # workspace → observation 包形成环，与 step.py 一律 TYPE_CHECKING
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.workspace import AssemblyWorkspace

# bootstrap 实体集只收直接观测（detect 产出的槽观测来源仅有 direct_line/direct_color；
# 口径窄于 assessment.MATCHED_SLOT_SOURCES——bootstrap 帧不经过归类，不会出现
# block_marker/propagated 来源）
_BOOTSTRAP_SLOT_SOURCES = frozenset({"direct_line", "direct_color"})


class ObservationExplorer:
    """运行时区域探索唯一 I/O 编排者（issue #1333 方案 §2 + #1331 W4）。

    构造窄依赖全部经注入（robot/vision/workspace/sites/log/cancel）；``motion``
    经 ``discover``/``survey`` 调用点注入（签名相对方案 §2 增加此参数：motion flow
    生命周期绑定单局任务，与 ``prior.build(motion=...)``、``measure_block(motion=...)``
    既有模式一致，不进构造期依赖）。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        sites: ObservationSiteStore,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        failure_limit: int = 3,
        recapture_delay_s: float = 1.0,
    ) -> None:
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._sites = sites
        self._log = log
        self._cancel = cancel
        self._failure_limit = failure_limit
        self._recapture_delay_s = recapture_delay_s
        # 会话内探索状态（session_id 为 None = 尚未绑定会话）
        self._session_id: str | None = None
        self._regions: dict[str, SemanticRegionBinding] = {}
        self._failures: list[ExplorationFailure] = []
        self._observations: list[ObservationSnapshot] = []
        self._revision = 1
        self._published: ExplorationSnapshot | None = None
        # 会话实例轨迹与事件历史（issue #1331 W4；新 session 清空）
        self._tracks: dict[str, BlockTrack] = {}
        self._transition_history: list[ObservationTransition] = []

    async def discover(self, *, session_id: str, required_role: str, stage: str, motion) -> ExplorationSnapshot:
        """对某语义角色做一次区域探索：遍历观察点直到单帧评估确认。

        session_id ≠ 当前会话即隐式重置全部探索状态（一局一个 session）。按
        ``sites_for(role)`` 的 priority 序遍历（经 ``eligible_waypoints`` 过滤未
        示教/重复点位），每轮：移动 → 采帧 → 空帧原地复拍一次 → 评估；CONFIRMED
        即落绑定、发布快照返回。按语义角色会话累计失败计数，达 ``failure_limit``
        停止遍历（移动耗时不算失败）。bootstrap（托盘基线未建）帧不跑归类/关联，
        直接评估槽观测建立基线。
        """
        if session_id != self._session_id:
            self._reset(session_id)
        self._log("agent", "explore_start", f"role={required_role} stage={stage}")

        sites = self._eligible_sites(required_role)
        if not sites:
            self._regions[required_role] = SemanticRegionBinding(
                role=required_role,
                status=RegionStatus.UNRESOLVED,
                site_ids=(),
                evidence_ids=(),
                confidence=None,
                reason="无可用观察点（全部未示教、禁用或重复）",
            )
            return self._publish(entities=())

        tried: list[str] = []
        last_candidate_reason: str | None = None
        for site in sites:
            self._cancel.checkpoint()
            await self._move_to_site(required_role, site, motion)
            frame = await self._capture(site, stage=stage, session_id=session_id)
            if not frame.color_candidates and not frame.tray_slots:
                # 空帧原地复拍一次（同一次尝试只复拍一回，以第二帧为准）
                self._log("agent", "explore_empty_recapture", f"site_id={site.site_id}")
                await asyncio.sleep(self._recapture_delay_s)
                frame = await self._capture(site, stage=stage, session_id=session_id)

            if required_role == "tray_area" and not self._workspace.tray_constellation():
                # bootstrap：基线未建不跑归类，直接评估槽观测（六槽色口径见模块 docstring）
                assessment = assess_tray_area(frame, None)
                entities: tuple[TraySlotObservation | BlockObservation, ...] = tuple(
                    slot
                    for slot in frame.tray_slots
                    if slot.source in _BOOTSTRAP_SLOT_SOURCES and slot.color in TRAY_SLOT_COLORS
                )
                binding = SemanticRegionBinding(
                    role=required_role,
                    status=assessment.status,
                    site_ids=assessment.site_ids,
                    evidence_ids=(frame.image_path,),
                    confidence=assessment.confidence,
                    reason=assessment.reason,
                )
                self._regions[required_role] = binding
                snapshot = self._publish(entities=entities)
            else:
                snapshot = await self._observe_frame(frame, site, (required_role,))
                binding = snapshot.binding_for(required_role)

            if binding.status is RegionStatus.CONFIRMED:
                self._log("agent", "explore_region_confirmed", f"role={required_role} site_id={site.site_id}")
                return snapshot

            # 未确认：记会话失败（按语义角色累计），达上限停止遍历
            self._failures.append(ExplorationFailure(role=required_role, site_id=site.site_id, reason=binding.reason))
            tried.append(site.site_id)
            self._log("agent", "explore_site_failed", f"site_id={site.site_id} reason={binding.reason}")
            if binding.status is RegionStatus.CANDIDATE:
                last_candidate_reason = binding.reason
            if self._role_failure_count(required_role) >= self._failure_limit:
                break

        # 遍历结束仍未确认：本轮出现过 CANDIDATE 则终态 CANDIDATE，否则 UNRESOLVED
        if last_candidate_reason is not None:
            binding = SemanticRegionBinding(
                role=required_role,
                status=RegionStatus.CANDIDATE,
                site_ids=tuple(tried),
                evidence_ids=(),
                confidence=None,
                reason=last_candidate_reason,
            )
        else:
            binding = SemanticRegionBinding(
                role=required_role,
                status=RegionStatus.UNRESOLVED,
                site_ids=tuple(tried),
                evidence_ids=(),
                confidence=None,
                reason=self._failures[-1].reason,
            )
        self._regions[required_role] = binding
        self._log(
            "agent",
            "explore_exhausted",
            f"role={required_role} failures={self._role_failure_count(required_role)} status={binding.status.value}",
        )
        return self._publish(entities=())

    async def survey(self, *, session_id: str, required_role: str, stage: str, motion) -> ExplorationSnapshot:
        """遍历该角色全部有效观察点，依靠全局关联合并同一物理实体（#1331 W4）。

        与 ``discover`` 区分：discover 找到一个可确认语义区即返回；survey 遍历
        全部有效观察点，每点走完整观察管线（轨迹跨观察位延续），最后发布合并
        快照。失败次数只统计真正失败（采集链路异常），不把正常移动/遮挡/耗时
        计为失败；评估未确认只记入绑定状态，不上涨失败计数。
        """
        if session_id != self._session_id:
            self._reset(session_id)
        self._log("agent", "survey_start", f"role={required_role} stage={stage}")

        sites = self._eligible_sites(required_role)
        if not sites:
            self._regions[required_role] = SemanticRegionBinding(
                role=required_role,
                status=RegionStatus.UNRESOLVED,
                site_ids=(),
                evidence_ids=(),
                confidence=None,
                reason="无可用观察点（全部未示教、禁用或重复）",
            )
            return self._publish(entities=())

        tried: list[str] = []
        last_snapshot: ExplorationSnapshot | None = None
        for site in sites:
            self._cancel.checkpoint()
            await self._move_to_site(required_role, site, motion)
            try:
                frame = await self._capture(site, stage=stage, session_id=session_id)
                if not frame.color_candidates and not frame.tray_slots:
                    self._log("agent", "survey_empty_recapture", f"site_id={site.site_id}")
                    await asyncio.sleep(self._recapture_delay_s)
                    frame = await self._capture(site, stage=stage, session_id=session_id)
                last_snapshot = await self._observe_frame(frame, site, (required_role,))
                tried.append(site.site_id)
            except Exception as exc:  # noqa: BLE001 - 采集链路异常即真正失败（不把移动/遮挡/耗时计为失败）
                self._failures.append(
                    ExplorationFailure(role=required_role, site_id=site.site_id, reason=f"survey 采集失败: {exc}")
                )
                self._log("agent", "survey_site_failed", f"site_id={site.site_id} reason={exc}")

        if last_snapshot is None:
            # 全部观察点采集失败：终态 UNRESOLVED（不作负语义结论，供调用方换点/补拍）
            binding = SemanticRegionBinding(
                role=required_role,
                status=RegionStatus.UNRESOLVED,
                site_ids=tuple(tried),
                evidence_ids=(),
                confidence=None,
                reason=self._failures[-1].reason,
            )
            self._regions[required_role] = binding
            self._log("agent", "survey_exhausted", f"role={required_role} failures={len(self._failures)}")
            return self._publish(entities=())
        # 重新发布当前状态：合并遍历末尾才追加的采集失败（last_snapshot 发布时
        # 尚未计入），轨迹/区域/实体与事件保持最后成功帧口径
        return self._publish(entities=last_snapshot.entities, transitions=last_snapshot.transitions)

    async def observe_at_current(
        self,
        *,
        site: ObservationSite,
        stage: str,
        session_id: str,
        roles: tuple[str, ...],
    ) -> ExplorationSnapshot:
        """读当前位姿采一帧并走完整观察管线（#1331 W4 公开入口）。

        每帧调用顺序固定：采帧 → workspace 导出 context → 候选归类（板先）→
        全局关联 → workspace 提交 → 更新轨迹 → 发布不可变快照；供单步链路
        （A4 迁移 step.py）与 survey 复用。session_id 与当前会话不符即隐式绑定
        新会话（新 session 清空轨迹与区域状态，与 discover/survey 一致）。
        """
        if session_id != self._session_id:
            self._reset(session_id)
        frame = await self._capture(site, stage=stage, session_id=session_id)
        return await self._observe_frame(frame, site, roles)

    async def capture_at_current(self, *, site: ObservationSite, stage: str, session_id: str) -> ObservationSnapshot:
        """读当前位姿采一帧并检测：不移动、不评估、不发布（只采原始帧低层入口）。

        session_id 与当前会话不符抛 ValueError（显式错误，不兜底隐式重置）。
        """
        if session_id != self._session_id:
            raise ValueError(f"session_id={session_id} 与当前探索会话不符（当前: {self._session_id}）")
        return await self._capture(site, stage=stage, session_id=session_id)

    def invalidate(self, *, session_id: str, roles: tuple[str, ...], reason: str) -> ExplorationSnapshot:
        """区域级失效（只在会话重置/世界系不可信时调用，非单步恢复手段）。

        对每个 role 落 UNRESOLVED 绑定（reason 透传）、revision 递增并重新发布
        快照（实体证据随世界系一并作废，entities 置空）。无当前会话（session_id
        与当前会话不符，含从未 discover/capture 过）抛 ValueError。
        """
        if session_id != self._session_id:
            raise ValueError(f"session_id={session_id} 与当前探索会话不符（当前: {self._session_id}）")
        for role in roles:
            self._regions[role] = SemanticRegionBinding(
                role=role,
                status=RegionStatus.UNRESOLVED,
                site_ids=(),
                evidence_ids=(),
                confidence=None,
                reason=reason,
            )
        return self._publish(entities=())

    def invalidate_instances(
        self,
        *,
        session_id: str,
        instance_ids: tuple[str, ...],
        reason: str,
    ) -> ExplorationSnapshot:
        """局部实例失效（#1331 W4）：只结束指定轨迹（state=ENDED），不清空无关
        区域/实例；其余轨迹与区域绑定原样保留。无当前会话抛 ValueError。
        """
        if session_id != self._session_id:
            raise ValueError(f"session_id={session_id} 与当前探索会话不符（当前: {self._session_id}）")
        for instance_id in instance_ids:
            track = self._tracks.get(instance_id)
            if track is None:
                continue
            self._tracks[instance_id] = replace(track, state=TrackState.ENDED)
            self._log("agent", "explore_invalidate_instance", f"instance_id={instance_id} reason={reason}")
        return self._publish(entities=())

    def snapshot(self, session_id: str) -> ExplorationSnapshot | None:
        """当前会话最后发布的探索快照；session 不符（含未绑定）返回 None。"""
        if session_id != self._session_id:
            return None
        return self._published

    # ─── 内部编排 ───

    def _reset(self, session_id: str) -> None:
        """绑定新会话并清空全部探索状态（一局一个 session，含实例轨迹与事件历史）。"""
        self._session_id = session_id
        self._regions = {}
        self._failures = []
        self._observations = []
        self._revision = 1
        self._published = None
        self._tracks = {}
        self._transition_history = []

    async def _observe_frame(
        self,
        frame: ObservationSnapshot,
        site: ObservationSite,
        roles: tuple[str, ...],
    ) -> ExplorationSnapshot:
        """单帧完整观察管线（#1331 W4 固定调用顺序）：

        采帧（调用方完成）→ workspace.observation_context() 导出 → 候选归类
        （板先）→ 全局一对一关联 → workspace 提交 → 更新轨迹 → 发布不可变快照。
        """
        context = self._workspace.observation_context()
        candidate_cls = classify_scene_candidates(snapshot=frame, context=context)
        self._ensure_fixed_tracks(context)
        # 已确认固连关系作为关联提示（ANOMALOUS 方块不作板归一化基准，#1331 §七.3）
        confirmed_hints = tuple(rel for rel in context.relations if rel.state is RelationState.CONFIRMED)
        association = associate_block_candidates(
            candidates=candidate_cls.block_candidates,
            tracks=tuple(self._tracks.values()),
            relation_hints=confirmed_hints,
            board_transform=candidate_cls.board_transform,
            revision=frame.snapshot_revision,
        )
        classification = finalize_scene_classification(candidate_cls, association)
        await self._commit_observations(classification)
        # 更新轨迹：关联结果即下一版完整轨迹（含 occluded/歧义保留/NEW 全量）
        self._tracks = {track.instance_id: track for track in association.tracks}
        self._transition_history.extend(classification.transitions)

        for role in roles:
            binding = self._assess_role(role, frame, site, classification)
            self._regions[role] = binding
        return self._publish(
            entities=classification.slots + classification.blocks,
            transitions=classification.transitions,
        )

    async def _commit_observations(self, classification) -> None:
        """workspace 临时提交（issue #1331 §八）。

        A3 原子入口（``apply_observation_transitions``）尚未存在，本票临时调用
        现有公开写方法实现等价提交：板移动（board_moved）→ commit_board_follow
        持久化+基线传播；明确独立移动的已固连方块（moved）→ 关系标异常。
        occluded/reappeared/capture_failed 不撤销固连。不得新增第二套写路径。

        TODO(#1357): 切换到 apply_observation_transitions 原子提交。
        """
        for transition in classification.transitions:
            if transition.kind == "board_moved" and transition.board_transform is not None:
                observed = {
                    slot.slot_id: SlotObservation(
                        x_m=slot.center_xy_m[0],
                        y_m=slot.center_xy_m[1],
                        frame_angle_deg=slot.frame_angle_deg,
                    )
                    for slot in classification.slots
                    if slot.source in MATCHED_SLOT_SOURCES
                }
                if observed:
                    # 持久化失败时 commit_board_follow 返回 False 且内存不动（两边一致停旧世界）
                    await self._workspace.commit_board_follow(transition.board_transform, observed)
            elif transition.kind == "moved" and transition.instance_id is not None:
                relation = self._workspace.relation_for_block(transition.instance_id)
                if relation is not None and relation.state is RelationState.CONFIRMED:
                    self._workspace.mark_relation_anomalous(
                        instance_id=transition.instance_id, reason=f"observe_moved:{transition.reason}"
                    )

    def _ensure_fixed_tracks(self, context) -> None:
        """把 workspace 已确认固连关系实例的种子轨迹补进 ``_tracks``（#1331 W4）。

        固连关系经 ``record_block_on_slot`` 建立于装配步，探索器新会话/新关系
        首帧观测前无轨迹；以基线槽位板基准坐标建立种子轨迹（固连轨迹的
        last_center_xy_m 存板归一化坐标，见 ``BlockTrack`` 字段注释），使槽上方块
        候选经全局关联延续固连实例 ID。ANOMALOUS/INVALIDATED 关系不建种子。
        """
        baseline = dict(context.tray_baseline)
        instance_colors = dict(context.instance_colors)
        for relation in context.relations:
            if relation.state is not RelationState.CONFIRMED:
                continue
            if relation.instance_id in self._tracks:
                continue
            slot = baseline.get(relation.slot_id)
            color = instance_colors.get(relation.instance_id)
            if slot is None or color is None:
                continue
            self._tracks[relation.instance_id] = BlockTrack(
                instance_id=relation.instance_id,
                color=color,
                size_mm=top_size_mm_for(color),
                state=TrackState.ACTIVE,
                last_center_xy_m=(slot.x_m, slot.y_m),
                position_sigma_m=None,
                last_angle_deg=None,
                last_seen_revision=self._revision,
                relation_slot_id=relation.slot_id,
                evidence_ids=(),
            )

    async def _capture(self, site: ObservationSite, *, stage: str, session_id: str) -> ObservationSnapshot:
        """读当前位姿经唯一采图入口采一帧（消耗一个 revision），计入会话累计。"""
        pose = await self._robot.get_pose()
        revision = self._revision
        self._revision += 1
        frame = await self._vision.capture_observation(
            site=site,
            stage=stage,
            capture_pose=pose,
            session_id=session_id,
            snapshot_revision=revision,
        )
        self._observations.append(frame)
        return frame

    async def _move_to_site(self, role: str, site: ObservationSite, motion) -> None:
        """role → 运动映射：tray_area→target 先验采样、block_area→source 先验
        采样、任务卡→任务卡观察位；其他 role 抛 ValueError。"""
        if role == "tray_area":
            await motion.sample_target_prior(site.waypoint)
        elif role == "block_area":
            await motion.sample_source_prior(site.waypoint)
        elif role in ("task_card_1", "task_card_2"):
            await motion.move_to_task_card_observation()
        else:
            raise ValueError(f"未知观察角色: {role}")

    def _eligible_sites(self, role: str) -> list[ObservationSite]:
        """sites_for(role) 经 eligible_waypoints 过滤未示教/重复点位（站位过滤纪律
        单点，sites.eligible_waypoints 全仓库唯一实现）。"""
        candidates = self._sites.sites_for(role)
        eligible_names, _skipped = eligible_waypoints(
            (site.waypoint for site in candidates),
            self._robot.waypoint_pose,
            on_skip=lambda name, reason: self._log("agent", "explore_skip_site", f"waypoint={name} reason={reason}"),
        )
        eligible = set(eligible_names)
        return [site for site in candidates if site.waypoint in eligible]

    def _assess_role(
        self,
        role: str,
        frame: ObservationSnapshot,
        site: ObservationSite,
        classification,
    ) -> SemanticRegionBinding:
        """按 role 对 finalize 后的场景分类做区域评估并落绑定。"""
        if role == "tray_area":
            assessment = assess_tray_area(frame, classification)
        elif role == "block_area":
            assessment = assess_block_area(frame, classification)
        elif role in ("task_card_1", "task_card_2"):
            # 帧未预检 → unresolved 是预期行为（预检由任务卡链路填充）
            assessment = assess_task_card(frame, expected_task=role)
        else:
            raise ValueError(f"未知观察角色: {role}")
        return SemanticRegionBinding(
            role=role,
            status=assessment.status,
            site_ids=(site.site_id,),
            evidence_ids=(frame.image_path,),
            confidence=assessment.confidence,
            reason=assessment.reason,
        )

    def _role_failure_count(self, role: str) -> int:
        """该 role 的会话累计失败次数（跨多次 discover 保留）。"""
        return sum(1 for failure in self._failures if failure.role == role)

    def _publish(
        self,
        *,
        entities: Sequence[TraySlotObservation | BlockObservation],
        transitions: tuple[ObservationTransition, ...] = (),
    ) -> ExplorationSnapshot:
        """组装当前探索快照并发布（消耗一个 revision；固连关系不镜像恒空）。"""
        snapshot = ExplorationSnapshot(
            session_id=self._session_id,
            revision=self._revision,
            regions=tuple(self._regions.values()),
            observations=tuple(self._observations),
            entities=tuple(entities),
            relations=(),
            failures=tuple(self._failures),
            tracks=tuple(self._tracks.values()),
            transitions=transitions,
        )
        self._revision += 1
        self._published = snapshot
        self._workspace.publish_exploration(snapshot)
        return snapshot


__all__ = ["ObservationExplorer"]
