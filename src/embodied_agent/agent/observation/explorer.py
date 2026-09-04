# SPDX-License-Identifier: Apache-2.0
"""运行时区域探索唯一 I/O 编排者（issue #1333 方案 §2 + 模块级 grilling 6/7 v2 决议
+ issue #1331 W4 会话实例轨迹）。

探索入口：
- ``discover``：按优先级遍历观察点（移动 → 采帧 → 空帧原地复拍一次 → 单帧评估），
  找到一个可确认语义区即返回；按语义角色会话累计失败计数（默认上限
  ``failure_limit``=3，移动耗时不算失败）；
- ``bootstrap_tray``（#1339 W2 / issue #1377）：开局任务二托盘六槽基线建立——
  单帧直接槽 ≥ 4 直接建基线（六槽完整 = direct + 传播补全）；视野不全时多观察
  点部分槽观测经**重合锚点闸**合并（共同槽位移超容差即弃缓存重立基准，无共同
  槽不拼接），凑齐六直接槽或遍历结束直接槽 ≥ 4 经终拟合 + 缺槽传播补全组
  ``TrayBaselineSubmission`` 供 ``workspace.record_tray_baseline`` 校验提交；
  静态档案 NOT_READY 不采帧（先受控建档）；不重试遍历、不猜；
- ``survey``：遍历该角色**全部**有效观察点并依靠全局关联合并同一物理实体
  （供 #1340 开局扫描全部方块）；失败只统计真正失败（采集链路异常），不把
  正常移动/遮挡/耗时计为失败；
- ``observe_at_current``：读当前位姿采一帧并走完整观察管线（采帧 → workspace
  导出 context → 候选归类（板先）→ 全局关联 → workspace 提交 → 更新轨迹 →
  发布不可变快照），供单步链路与 survey 复用；
- ``capture_at_current``：保留为「只采原始帧」低层入口（不移动、不评估、不发布）；
- ``invalidate``：区域级失效（只在会话重置/世界系不可信时调用，非单步恢复手段）；
- ``invalidate_instances``：局部实例失效——只结束指定轨迹，不清空无关区域/实例；
- ``snapshot``：当前会话最后发布的探索快照查询（session 不符返回 None）；
- ``tray_baseline_submission``：本会话 bootstrap 产出的基线提交包查询
  （session 不符返回 None）。

会话生命周期：一局一个 session_id（任务二 start() 生成）；``discover``/``survey``/
``bootstrap_tray`` 传入**新的** session_id 即隐式重置全部探索状态（含实例轨迹、
事件历史与托盘 bootstrap 合并缓存/提交包）。revision
从 1 起单调递增，每次采图（含空帧复拍与 capture_at_current/observe_at_current）
与每次快照发布（discover/survey/observe/bootstrap_tray 各出口/invalidate*）各消耗一个，
帧与快照共享同一递增序列。

实例轨迹（issue #1331 W4）：``_tracks: dict[str, BlockTrack]`` 持有会话内临时
实例轨迹，每帧经 ``associate_block_candidates`` 全局一对一关联推进；固连实例
（workspace 已确认 CONFIRMED 关系）在首帧观测前以基线槽位板基准坐标建立种子
轨迹，保证槽上方块候选关联延续固连实例 ID。``_transition_history`` 累计会话内
事件历史（快照只携带本帧事件元组）。

workspace 提交（issue #1331 §八/#1357）：统一经 ``workspace.apply_observation_transitions``
以整帧 transition 元组为原子提交单位（先验证全部事件 → board_moved 复用
commit_board_follow 持久化+基线传播 → 明确独立移动的已固连方块转 ANOMALOUS →
任一验证或板提交失败不应用其余内存变化）；occluded/reappeared/capture_failed
不撤销固连。观察链不得绕过原子入口逐项调用现有写方法；提交失败
（applied=False）时 explorer 显式抛错——不更新轨迹、不发布该帧，发布快照
不得声称未提交的状态变化（端到端原子性）。

快照 ``relations`` 恒空 tuple：方块-槽位固连关系唯一事实源在 workspace aggregate，
快照不镜像。六槽色口径直接复用 ``assessment.TRAY_SLOT_COLORS``（其自
``robot_protocol.colors.ZH_TO_EN`` 派生——九色减纯块色，bootstrap 实体集与场景
归类共用同一集合，不另建第二份）。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from embodied_agent.agent.observation.assessment import (
    MIN_FIT_ANCHORS,
    SLOT_MATCH_TOLERANCE_M,
    TRAY_BASELINE_MIN_DIRECT_SLOTS,
    TRAY_RMS_GATE_M,
    TRAY_SLOT_COLORS,
    ProfileSlotMatch,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    board_transform_from_anchors,
    classify_scene_candidates,
    complete_slots_from_profile,
    finalize_scene_classification,
    match_slots_to_profile,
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
    SceneClassification,
    SemanticRegionBinding,
    TrackState,
    TrayBaselineSubmission,
)
from embodied_agent.agent.observation.sites import ObservationSiteStore, eligible_waypoints
from embodied_agent.agent.tray_profile.models import TRAY_PROFILE_SLOT_IDS, TrayConstellationProfile
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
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
    from embodied_agent.agent.tray_profile.store import TrayProfileStore
    from embodied_agent.agent.workspace import AssemblyWorkspace, ObservationCommitResult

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
        tray_profile_store: TrayProfileStore | None = None,
    ) -> None:
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._sites = sites
        self._log = log
        self._cancel = cancel
        self._failure_limit = failure_limit
        self._recapture_delay_s = recapture_delay_s
        # 静态托盘构型档案 store（#1339 W2）：None = 未接线——bootstrap_tray 显式
        # RuntimeError（组合根纪律，与 step.py follower 未接线同口径）
        self._tray_profile_store = tray_profile_store
        # 会话静态档案缓存（#1380/#1373）：会话绑定后 load 一次（避免每帧读盘），
        # bootstrap_tray 与 _observe_frame 共用；store 未接线/无档案 = None（classify
        # 降级路径）
        self._session_profile: TrayConstellationProfile | None = None
        self._session_profile_loaded = False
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
        # 托盘 bootstrap 合并缓存（#1339 W2；新 session 清空）：跨观察点 direct 槽
        # 观测按槽键累积，六槽齐经重合锚点闸 + 终拟合组提交包
        self._tray_merge_cache: dict[str, TraySlotObservation] | None = None
        self._tray_merge_anchor_frame: str | None = None  # 基准帧证据（image_path）
        self._tray_baseline_submission: TrayBaselineSubmission | None = None
        self._tray_merge_reason = ""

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
            return self._publish_unavailable(required_role)

        tried: list[str] = []
        last_candidate_reason: str | None = None
        for site in sites:
            self._cancel.checkpoint()
            await self._move_to_site(required_role, site, motion)
            frame = await self._capture_with_recapture(
                site, stage=stage, session_id=session_id, event="explore_empty_recapture"
            )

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
            return self._publish_unavailable(required_role)

        tried: list[str] = []
        last_snapshot: ExplorationSnapshot | None = None
        for site in sites:
            self._cancel.checkpoint()
            await self._move_to_site(required_role, site, motion)
            try:
                # 只包采集链路（采帧 + 空帧复拍）；归类/关联/workspace 帧级提交等
                # 观察管线逻辑错误直接上抛（与 discover 口径一致），不当采集失败吞掉
                frame = await self._capture_with_recapture(
                    site, stage=stage, session_id=session_id, event="survey_empty_recapture"
                )
            except Exception as exc:  # noqa: BLE001 - 采集链路异常即真正失败（不把移动/遮挡/耗时计为失败）
                self._failures.append(
                    ExplorationFailure(role=required_role, site_id=site.site_id, reason=f"survey 采集失败: {exc}")
                )
                self._log("agent", "survey_site_failed", f"site_id={site.site_id} reason={exc}")
                continue
            last_snapshot = await self._observe_frame(frame, site, (required_role,))
            tried.append(site.site_id)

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

    async def bootstrap_tray(self, *, session_id: str, stage: str, motion) -> ExplorationSnapshot:
        """开局任务二托盘基线 bootstrap（#1339 W2 / issue #1377）：多观察点六槽
        完整逻辑模型建立，产出 ``TrayBaselineSubmission`` 供 workspace 校验提交。

        流程（固定，不重试遍历、不猜）：

        1. 会话绑定/重置；``store.load()`` 无档案（NOT_READY）→ 发布 UNRESOLVED
           绑定返回（不采帧——先受控建档）；
        2. 遍历 ``tray_area`` 有效观察点：移动 → 采帧 → 单帧候选对静态档案联合
           匹配（``match_slots_to_profile``）；
        3. 单帧直接槽 ≥ ``TRAY_BASELINE_MIN_DIRECT_SLOTS``(=4) → 直接组提交包
           （六槽完整 = direct + propagated 传播补全；direct==6 最优路径；
           3 个 = MIN_FIT_ANCHORS 可拟合但无冗余，不提交——锚点不足换观察位）；
        4. 部分槽 → 合并缓存跨帧累积：首帧 direct 槽 ≥ ``MIN_FIT_ANCHORS`` 立基准；
           后续帧与缓存做**重合锚点校验**——共同槽键的 direct 槽世界坐标差全部
           ≤ ``SLOT_MATCH_TOLERANCE_M`` 才并入新增槽（容差未校准待 #1351）；任一
           重合槽超容差（重合点移动/矛盾）→ 丢弃全部缓存，以本帧 direct 槽重立
           基准（<3 则缓存清空待下帧）；无共同槽键 → 不得拼接（跳过该帧不合并）；
        5. 缓存直接槽凑齐六色 → 用缓存全部槽对档案终拟合
           （``board_transform_from_anchors``，锚 = 档案局部坐标），RMS ≤
           ``TRAY_RMS_GATE_M`` → 组提交包（evidence = 各槽证据帧并集去重）；
           终拟合失败 → 清缓存重立基准；
        6. 遍历结束缓存直接槽 ≥ 4 → 终拟合过闸后**缺槽经拟合变换传播补全**组
           六槽完整提交包（source=propagated、visible=False；补全构造单点
           ``complete_slots_from_profile``）；直接槽 <4 或拟合不过闸 → 不猜；
        7. 仍无提交包：有部分槽证据 CANDIDATE（合并后 N/6 槽）/ 无锚点
           UNRESOLVED；调用方按失败处理。
        """
        if self._tray_profile_store is None:
            raise RuntimeError("板构型档案 store 未接线（组合根必须注入 TrayProfileStore）")
        if session_id != self._session_id:
            self._reset(session_id)
        self._log("agent", "tray_bootstrap_start", f"stage={stage}")

        # 会话档案缓存单点（#1380/#1373）：bootstrap 与 _observe_frame 共用一次 load
        self._ensure_session_profile()
        profile = self._session_profile
        if profile is None:
            binding = SemanticRegionBinding(
                role="tray_area",
                status=RegionStatus.UNRESOLVED,
                site_ids=(),
                evidence_ids=(),
                confidence=None,
                reason="静态托盘构型档案未建立（NOT_READY），需先受控建档",
            )
            self._regions["tray_area"] = binding
            self._log("agent", "tray_bootstrap_not_ready", "档案 NOT_READY，不采帧")
            return self._publish(entities=())

        sites = self._eligible_sites("tray_area")
        if not sites:
            return self._publish_unavailable("tray_area")

        tried: list[str] = []
        for site in sites:
            self._cancel.checkpoint()
            await self._move_to_site("tray_area", site, motion)
            frame = await self._capture_with_recapture(
                site, stage=stage, session_id=session_id, event="tray_bootstrap_recapture"
            )
            tried.append(site.site_id)

            match = match_slots_to_profile(candidates=frame.tray_slots, profile=profile)
            submission = self._absorb_tray_frame(match, profile=profile, frame_path=frame.image_path)
            if submission is not None:
                return self._confirm_tray_bootstrap(submission, tried)

            cache_slots = tuple(self._tray_merge_cache.values()) if self._tray_merge_cache else ()
            self._failures.append(
                ExplorationFailure(role="tray_area", site_id=site.site_id, reason=self._tray_merge_reason)
            )
            self._regions["tray_area"] = SemanticRegionBinding(
                role="tray_area",
                status=RegionStatus.CANDIDATE if cache_slots else RegionStatus.UNRESOLVED,
                site_ids=(site.site_id,),
                evidence_ids=(frame.image_path,),
                confidence=len(cache_slots) / len(TRAY_PROFILE_SLOT_IDS) if cache_slots else None,
                reason=f"合并后 {len(cache_slots)}/{len(TRAY_PROFILE_SLOT_IDS)} 槽（{self._tray_merge_reason}）",
            )
            self._publish(entities=cache_slots)

        # 遍历结束仍未凑齐六直接槽：直接槽过闸 → 终拟合 + 缺槽传播补全提交
        # （#1339 W2 评审 Spec-P2-1：足够锚点时传播隐藏槽进完整逻辑基线）；
        # 否则不重试、不猜（调用方按失败处理）
        finalized = self._finalize_tray_submission(profile)
        if finalized is not None:
            return self._confirm_tray_bootstrap(finalized, tried)

        cache_slots = tuple(self._tray_merge_cache.values()) if self._tray_merge_cache else ()
        if cache_slots:
            binding = SemanticRegionBinding(
                role="tray_area",
                status=RegionStatus.CANDIDATE,
                site_ids=tuple(tried),
                evidence_ids=(),
                confidence=len(cache_slots) / len(TRAY_PROFILE_SLOT_IDS),
                reason=f"合并后 {len(cache_slots)}/{len(TRAY_PROFILE_SLOT_IDS)} 槽，未凑齐六槽",
            )
        else:
            binding = SemanticRegionBinding(
                role="tray_area",
                status=RegionStatus.UNRESOLVED,
                site_ids=tuple(tried),
                evidence_ids=(),
                confidence=None,
                reason=self._failures[-1].reason if self._failures else "无可用锚点",
            )
        self._regions["tray_area"] = binding
        self._log(
            "agent",
            "tray_bootstrap_exhausted",
            f"merged={len(cache_slots)}/{len(TRAY_PROFILE_SLOT_IDS)} status={binding.status.value}",
        )
        return self._publish(entities=cache_slots)

    def tray_baseline_submission(self, session_id: str) -> TrayBaselineSubmission | None:
        """本会话 bootstrap 产出的基线提交包；session 不符（含未 bootstrap）返回 None。"""
        if session_id != self._session_id:
            return None
        return self._tray_baseline_submission

    def _absorb_tray_frame(
        self,
        match: ProfileSlotMatch,
        *,
        profile: TrayConstellationProfile,
        frame_path: str,
    ) -> TrayBaselineSubmission | None:
        """单帧匹配结果并入合并缓存（#1339 W2 合并状态机核心）。

        返回非 None = 本帧即组出提交包（单帧直接槽 ≥ ``TRAY_BASELINE_MIN_DIRECT_SLOTS``
        直接组包，或合并凑齐六直接槽且终拟合过闸）；None = 本帧未组包（缓存状态
        已按重合锚点闸推进，进展记入 ``_tray_merge_reason``）。只消费
        ``match.status == "ok"`` 帧（非 ok 帧不并入任何状态）。
        """
        if match.status != "ok":
            self._tray_merge_reason = f"本帧匹配 {match.status}：{match.reason}"
            return None
        direct: dict[str, TraySlotObservation] = {
            slot.slot_id: slot
            for slot in match.slots
            if slot.slot_id in match.matched_slot_ids and slot.color in TRAY_SLOT_COLORS
        }
        if len(direct) >= TRAY_BASELINE_MIN_DIRECT_SLOTS:
            # 单帧直接锚点过闸：六槽完整输出（direct + propagated 传播补全）直接
            # 组包；direct==6 最优，4-5 = 直接命中 + 传播补全。闸值理由见
            # TRAY_BASELINE_MIN_DIRECT_SLOTS 注释；3 个（= MIN_FIT_ANCHORS 可拟合
            # 但无冗余）不提交，走合并/下一观察点（锚点不足换观察位）
            total = len(TRAY_PROFILE_SLOT_IDS)
            self._tray_merge_reason = (
                "单帧六槽完整"
                if len(direct) == total
                else f"单帧 {len(direct)} 直接命中 + {total - len(direct)} 槽传播补全"
            )
            return TrayBaselineSubmission(
                slots=match.slots,
                profile_revision=profile.revision,
                board_transform=match.board_transform,
                anchor_slot_ids=match.matched_slot_ids,
                evidence_ids=(frame_path,),
            )

        cache = self._tray_merge_cache
        if cache is None:
            if len(direct) >= MIN_FIT_ANCHORS:
                self._rebuild_tray_base(direct, frame_path)
                self._tray_merge_reason = f"基准帧 {len(direct)} 槽"
            else:
                self._tray_merge_reason = f"本帧 direct 槽 {len(direct)} 个 < {MIN_FIT_ANCHORS}，无法立基准"
            return None

        common = sorted(set(cache) & set(direct))
        if not common:
            self._tray_merge_reason = "与缓存无共同槽键，不得拼接（跳过本帧）"
            return None
        moved = [
            slot_id
            for slot_id in common
            if math.hypot(
                cache[slot_id].center_xy_m[0] - direct[slot_id].center_xy_m[0],
                cache[slot_id].center_xy_m[1] - direct[slot_id].center_xy_m[1],
            )
            > SLOT_MATCH_TOLERANCE_M
        ]
        if moved:
            # 重合锚点移动/矛盾：丢弃全部合并缓存，以本帧 direct 槽重立基准
            self._log(
                "agent",
                "tray_bootstrap_cache_reset",
                f"重合槽 {','.join(moved)} 位移超容差，丢弃缓存重立基准（基准帧 {self._tray_merge_anchor_frame}）",
            )
            self._rebuild_tray_base(direct, frame_path)
            self._tray_merge_reason = (
                f"重合槽位移超容差，重立基准 {len(direct)} 槽"
                if self._tray_merge_cache is not None
                else "重合槽位移超容差且本帧 direct 槽不足，缓存清空待下帧"
            )
            return None

        for slot_id, slot in direct.items():
            if slot_id not in cache:
                cache[slot_id] = self._with_frame_evidence(slot, frame_path)
        self._tray_merge_reason = f"缓存累计 {len(cache)} 槽"

        if len(cache) < len(TRAY_PROFILE_SLOT_IDS):
            return None  # 未凑齐六直接槽：留待后续帧并入或遍历结束传播补全
        # 缓存直接槽凑齐六色：终拟合过闸组包（全 direct 透传）
        fitted = self._fit_cache_transform(profile)
        if fitted is None or fitted.rms_residual_m > TRAY_RMS_GATE_M:
            rms_text = "拟合失败" if fitted is None else f"RMS {fitted.rms_residual_m * 1000.0:.1f}mm 超闸"
            self._log("agent", "tray_bootstrap_cache_reset", f"终拟合 {rms_text}，丢弃缓存重立基准")
            self._rebuild_tray_base(direct, frame_path)
            self._tray_merge_reason = f"终拟合 {rms_text}，重立基准"
            return None
        self._tray_merge_reason = "多观察点合并六槽完整（重合锚点闸通过）"
        return self._assemble_tray_submission(profile=profile, transform=fitted)

    def _finalize_tray_submission(self, profile: TrayConstellationProfile) -> TrayBaselineSubmission | None:
        """遍历结束的传播补全收口（#1339 W2 评审 Spec-P2-1）：缓存直接槽 ≥
        ``TRAY_BASELINE_MIN_DIRECT_SLOTS`` 且终拟合过闸 → 缺槽经拟合变换传播补全
        组六槽完整提交包（source=propagated、visible=False，补全构造单点
        ``complete_slots_from_profile``）；直接槽不足或拟合不过闸 → None
        （维持 CANDIDATE 安全失败，不猜）。
        """
        cache = self._tray_merge_cache
        if cache is None or len(cache) < TRAY_BASELINE_MIN_DIRECT_SLOTS:
            return None
        fitted = self._fit_cache_transform(profile)
        if fitted is None or fitted.rms_residual_m > TRAY_RMS_GATE_M:
            rms_text = "拟合失败" if fitted is None else f"RMS {fitted.rms_residual_m * 1000.0:.1f}mm 超闸"
            self._log(
                "agent",
                "tray_bootstrap_finalize_failed",
                f"遍历结束终拟合 {rms_text}，直接槽 {len(cache)} 个不传播提交（安全失败）",
            )
            self._tray_merge_reason = f"终拟合 {rms_text}，直接槽 {len(cache)} 个不传播提交"
            return None
        total = len(TRAY_PROFILE_SLOT_IDS)
        self._tray_merge_reason = f"合并后 {len(cache)} 直接命中 + {total - len(cache)} 槽传播补全"
        return self._assemble_tray_submission(profile=profile, transform=fitted)

    def _confirm_tray_bootstrap(self, submission: TrayBaselineSubmission, tried: Sequence[str]) -> ExplorationSnapshot:
        """落 CONFIRMED 绑定并发布提交包实体（单帧/合并凑齐/传播补全共用的成功出口）。"""
        self._tray_baseline_submission = submission
        self._regions["tray_area"] = SemanticRegionBinding(
            role="tray_area",
            status=RegionStatus.CONFIRMED,
            site_ids=tuple(tried),
            evidence_ids=submission.evidence_ids,
            confidence=len(submission.anchor_slot_ids) / len(submission.slots),
            reason=self._tray_merge_reason,
        )
        self._log(
            "agent",
            "tray_bootstrap_confirmed",
            f"anchors={len(submission.anchor_slot_ids)} evidence={len(submission.evidence_ids)}",
        )
        return self._publish(entities=submission.slots)

    def _rebuild_tray_base(self, direct: Mapping[str, TraySlotObservation], frame_path: str) -> None:
        """以本帧 direct 槽重立合并基准（首帧立基准/重合失败/终拟合失败三处单点）：
        ≥ ``MIN_FIT_ANCHORS`` 才立缓存（槽观测登记来源帧证据），否则缓存清空待下帧。"""
        self._tray_merge_cache = (
            {slot_id: self._with_frame_evidence(slot, frame_path) for slot_id, slot in direct.items()}
            if len(direct) >= MIN_FIT_ANCHORS
            else None
        )
        self._tray_merge_anchor_frame = frame_path if self._tray_merge_cache is not None else None

    def _fit_cache_transform(self, profile: TrayConstellationProfile) -> BoardTransform | None:
        """缓存全部 direct 槽对档案局部构型终拟合（锚 = 档案局部坐标，复用
        ``board_transform_from_anchors`` 不复制拟合数学）。"""
        cache = self._tray_merge_cache or {}
        profile_by_id = {slot.slot_id: slot for slot in profile.slots}
        return board_transform_from_anchors(
            [
                (
                    SlotObservation(
                        x_m=profile_by_id[slot_id].x_m,
                        y_m=profile_by_id[slot_id].y_m,
                        frame_angle_deg=profile_by_id[slot_id].direction_deg,
                    ),
                    SlotObservation(
                        x_m=cache[slot_id].center_xy_m[0],
                        y_m=cache[slot_id].center_xy_m[1],
                        frame_angle_deg=cache[slot_id].frame_angle_deg,
                    ),
                )
                for slot_id in TRAY_PROFILE_SLOT_IDS
                if slot_id in cache and slot_id in profile_by_id
            ]
        )

    def _assemble_tray_submission(
        self, *, profile: TrayConstellationProfile, transform: BoardTransform
    ) -> TrayBaselineSubmission:
        """缓存 direct 槽 + 缺槽经终拟合传播补全组提交包（补全构造单点；缓存
        全 direct 时即全直接透传；evidence = 各槽证据帧并集去重）。"""
        cache = self._tray_merge_cache or {}
        evidence = tuple(dict.fromkeys(item for slot in cache.values() for item in slot.evidence_ids))
        return TrayBaselineSubmission(
            slots=complete_slots_from_profile(cache, profile=profile, transform=transform),
            profile_revision=profile.revision,
            board_transform=transform,
            anchor_slot_ids=tuple(slot_id for slot_id in TRAY_PROFILE_SLOT_IDS if slot_id in cache),
            evidence_ids=evidence,
        )

    @staticmethod
    def _with_frame_evidence(slot: TraySlotObservation, frame_path: str) -> TraySlotObservation:
        """缓存槽观测登记来源帧证据（保序去重；保留原 evidence_ids）。"""
        return replace(slot, evidence_ids=tuple(dict.fromkeys((*slot.evidence_ids, frame_path))))

    # ─── 内部编排 ───

    def _reset(self, session_id: str) -> None:
        """绑定新会话并清空全部探索状态（一局一个 session，含实例轨迹、事件历史
        与托盘 bootstrap 合并缓存/提交包）。"""
        self._session_id = session_id
        self._regions = {}
        self._failures = []
        self._observations = []
        self._revision = 1
        self._published = None
        self._tracks = {}
        self._transition_history = []
        self._tray_merge_cache = None
        self._tray_merge_anchor_frame = None
        self._tray_baseline_submission = None
        self._tray_merge_reason = ""
        self._session_profile = None
        self._session_profile_loaded = False

    def _ensure_session_profile(self) -> None:
        """会话首次观察前加载静态构型档案一次（#1380/#1373）。

        classify 无容差板先拟合的 profile 入参来源；只在会话绑定后首次消费时
        load（避免每帧读盘），bootstrap_tray 同用本缓存不双读。store 未接线 →
        缓存 None = classify 恒等降级路径（【删除时限：#1351 联合验收后删除
        降级路径，生产恒接线】）；store.load() 抛错（损坏/手改档案读取即抛）直接
        上抛显式失败——档案损坏是配置错误必须暴露，且缓存标记在 load 成功后才
        置位，后续帧重试 load 继续显式失败，不静默降级为恒等路径。
        """
        if self._session_profile_loaded:
            return
        if self._tray_profile_store is None:
            self._session_profile = None
            self._session_profile_loaded = True
            return
        self._session_profile = self._tray_profile_store.load()
        self._session_profile_loaded = True

    async def _observe_frame(
        self,
        frame: ObservationSnapshot,
        site: ObservationSite,
        roles: tuple[str, ...],
    ) -> ExplorationSnapshot:
        """单帧完整观察管线（#1331 W4 固定调用顺序）：

        采帧（调用方完成）→ workspace.observation_context() 导出 → 候选归类
        （板先）→ 全局一对一关联 → workspace 提交 → 更新轨迹 → 发布不可变快照。
        提交失败（applied=False）显式抛错：不更新轨迹、不发布该帧——发布快照
        不得声称未提交的状态变化（端到端原子性，#1357）。
        """
        context = self._workspace.observation_context()
        # 会话档案注入（#1380/#1373）：profile 非 None 时 classify 走无容差板先
        # 拟合；baseline_transform 已由 workspace.observation_context 导出
        self._ensure_session_profile()
        if self._session_profile is not None:
            context = replace(context, profile=self._session_profile)
        candidate_cls = classify_scene_candidates(snapshot=frame, context=context)
        self._ensure_fixed_tracks(context)
        # 已确认固连关系作为关联提示（ANOMALOUS 方块不作板归一化基准，#1331 §七.3）
        confirmed_hints = tuple(rel for rel in context.relations if rel.state is RelationState.CONFIRMED)
        # ENDED 轨迹不参与关联匹配——失效即终结（#1331 W4 invalidate_instances
        # 语义）：自身动作放置后失效的轨迹若仍参与匹配，复检帧会把「源区→槽内」
        # 判为独立 moved，CONFIRMED 关系被误标 ANOMALOUS（联合验收 5+1 暴露）
        ended_tracks = {tid: track for tid, track in self._tracks.items() if track.state is TrackState.ENDED}
        association = associate_block_candidates(
            candidates=candidate_cls.block_candidates,
            tracks=tuple(track for track in self._tracks.values() if track.state is not TrackState.ENDED),
            relation_hints=confirmed_hints,
            board_transform=candidate_cls.board_transform,
            revision=frame.snapshot_revision,
        )
        classification = finalize_scene_classification(candidate_cls, association)
        commit = await self._commit_observations(classification)
        if not commit.applied:
            self._log("agent", "observe_commit_failed", f"session={self._session_id} reason={commit.reason}")
            raise RuntimeError(f"观察事件帧级提交失败（{commit.reason}），本帧不更新轨迹、不发布快照")
        # 更新轨迹：关联结果即下一版完整轨迹（含 occluded/歧义保留/NEW 全量）；
        # ENDED 轨迹仅在表留存（历史追溯），不参与后续帧的关联匹配
        self._tracks = {track.instance_id: track for track in association.tracks}
        self._tracks.update(ended_tracks)
        self._transition_history.extend(classification.transitions)

        for role in roles:
            binding = self._assess_role(role, frame, site, classification)
            self._regions[role] = binding
        return self._publish(
            entities=classification.slots + classification.blocks,
            transitions=classification.transitions,
            classification=classification,
        )

    async def _commit_observations(self, classification) -> ObservationCommitResult:
        """workspace 帧级原子提交（issue #1331 §八/#1357）。

        统一经 ``workspace.apply_observation_transitions`` 以整帧 transition
        元组为提交单位：先验证全部事件 → board_moved 复用 commit_board_follow
        （持久化+基线传播）→ 明确独立移动的已固连方块经 mark_relation_anomalous
        转 ANOMALOUS；occluded/reappeared/capture_failed 不撤销固连。任一验证或
        板提交失败返回 applied=False（旧基线与关系保持不变，无半更新），由调用方
        决定后续处置。
        """
        return await self._workspace.apply_observation_transitions(classification.transitions)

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

    async def _capture_with_recapture(
        self,
        site: ObservationSite,
        *,
        stage: str,
        session_id: str,
        event: str,
    ) -> ObservationSnapshot:
        """采帧 + 空帧原地复拍一次（discover/survey 共用，仅日志事件名不同）。

        同一次尝试只复拍一回，以第二帧为准。
        """
        frame = await self._capture(site, stage=stage, session_id=session_id)
        if not frame.color_candidates and not frame.tray_slots:
            self._log("agent", event, f"site_id={site.site_id}")
            await asyncio.sleep(self._recapture_delay_s)
            frame = await self._capture(site, stage=stage, session_id=session_id)
        return frame

    def _publish_unavailable(self, role: str) -> ExplorationSnapshot:
        """无可用观察点：UNRESOLVED 绑定 + 空实体发布（discover/survey 共用）。"""
        self._regions[role] = SemanticRegionBinding(
            role=role,
            status=RegionStatus.UNRESOLVED,
            site_ids=(),
            evidence_ids=(),
            confidence=None,
            reason="无可用观察点（全部未示教、禁用或重复）",
        )
        return self._publish(entities=())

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
        classification: SceneClassification | None = None,
    ) -> ExplorationSnapshot:
        """组装当前探索快照并发布（消耗一个 revision；固连关系不镜像恒空）。

        classification 只在完整观察管线出口携带（#1373 直消费入口：六槽完整 +
        无容差板先拟合的真实板变换与观测位置）；其他发布路径不传 = None。
        """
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
            classification=classification,
        )
        self._revision += 1
        self._published = snapshot
        self._workspace.publish_exploration(snapshot)
        return snapshot


__all__ = ["ObservationExplorer"]
