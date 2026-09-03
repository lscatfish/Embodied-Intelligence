# SPDX-License-Identifier: Apache-2.0
"""运行时区域探索唯一 I/O 编排者（issue #1333 方案 §2 + 模块级 grilling 6/7 v2 决议）。

探索状态机四入口：
- ``discover``：按优先级遍历观察点（移动 → 采帧 → 空帧原地复拍一次 → 单帧评估），
  确认即发布快照返回；按语义角色会话累计失败计数（默认上限 ``failure_limit``=3，
  移动耗时不算失败）；
- ``capture_at_current``：不移动、不评估、不发布——读当前位姿采一帧并检测，供
  单步链路（托盘槽侧/复检）复用唯一采图入口（``VisionService.capture_observation``）
  并统一分配 revision；
- ``invalidate``：区域级失效（模块 6 v2 决议：只在会话重置/世界系不可信时调用，
  不是单步恢复手段；生产唯一 discover 调用 = 任务二 bootstrap 的 tray_area）——
  对每个 role 落 UNRESOLVED 绑定并重新发布快照（实体证据随世界系一并作废）；
- ``snapshot``：当前会话最后发布的探索快照查询（session 不符返回 None）。

会话生命周期：一局一个 session_id（任务二 start() 生成）；``discover`` 传入**新的**
session_id 即隐式重置全部探索状态。revision 从 1 起单调递增，每次采图（含空帧
复拍与 capture_at_current）与每次快照发布（discover 各出口/invalidate）各消耗一个，
帧与快照共享同一递增序列。

快照 ``relations`` 恒空 tuple：方块-槽位固连关系唯一事实源在 workspace aggregate，
快照不镜像。六槽色口径直接复用 ``assessment.TRAY_SLOT_COLORS``（其自
``robot_protocol.colors.ZH_TO_EN`` 派生——九色减纯块色，bootstrap 实体集与场景
归类共用同一集合，不另建第二份）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from embodied_agent.agent.observation.assessment import (
    TRAY_SLOT_COLORS,
    RegionAssessment,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    candidates_by_color,
    classify_scene_candidates,
)
from embodied_agent.agent.observation.models import (
    BlockObservation,
    ExplorationFailure,
    ExplorationSnapshot,
    RegionStatus,
    SemanticRegionBinding,
)
from embodied_agent.agent.observation.sites import ObservationSiteStore, eligible_waypoints
from embodied_agent.robot.service import RobotService
from embodied_agent.vision.models import (
    ObservationSite,
    ObservationSnapshot,
    TraySlotObservation,
)
from embodied_agent.vision.service import VisionService

if TYPE_CHECKING:
    # 协作取消守卫经构造注入（鸭子型 checkpoint）；运行时 import 会经 context →
    # workspace → observation 包形成环，与 step.py 一律 TYPE_CHECKING
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.workspace import AssemblyWorkspace

# bootstrap 实体集只收直接观测（detect 产出的槽观测来源仅有 direct_line/direct_color；
# 口径窄于 assessment._MATCHED_SLOT_SOURCES——bootstrap 帧不经过归类，不会出现
# block_marker/propagated 来源）
_BOOTSTRAP_SLOT_SOURCES = frozenset({"direct_line", "direct_color"})


class ObservationExplorer:
    """运行时区域探索唯一 I/O 编排者（issue #1333 方案 §2）。

    构造窄依赖全部经注入（robot/vision/workspace/sites/log/cancel）；``motion``
    经 ``discover`` 调用点注入（签名相对方案 §2 增加此参数：motion flow 生命周期
    绑定单局任务，与 ``prior.build(motion=...)``、``measure_block(motion=...)``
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

    async def discover(self, *, session_id: str, required_role: str, stage: str, motion) -> ExplorationSnapshot:
        """对某语义角色做一次区域探索：遍历观察点直到单帧评估确认。

        session_id ≠ 当前会话即隐式重置全部探索状态（一局一个 session）。按
        ``sites_for(role)`` 的 priority 序遍历（经 ``eligible_waypoints`` 过滤未
        示教/重复点位），每轮：移动 → 采帧 → 空帧原地复拍一次 → 评估；CONFIRMED
        即落绑定、发布快照返回。按语义角色会话累计失败计数，达 ``failure_limit``
        停止遍历（移动耗时不算失败）。
        """
        if session_id != self._session_id:
            self._reset(session_id)
        self._log("agent", "explore_start", f"role={required_role} stage={stage}")

        candidates = self._sites.sites_for(required_role)
        eligible_names, _skipped = eligible_waypoints(
            (site.waypoint for site in candidates),
            self._robot.waypoint_pose,
            on_skip=lambda name, reason: self._log("agent", "explore_skip_site", f"waypoint={name} reason={reason}"),
        )
        eligible = set(eligible_names)
        sites = [site for site in candidates if site.waypoint in eligible]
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
        last_entities: tuple[TraySlotObservation | BlockObservation, ...] = ()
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

            assessment, entities = self._assess_frame(required_role, frame)
            last_entities = entities
            if assessment.status is RegionStatus.CONFIRMED:
                self._regions[required_role] = SemanticRegionBinding(
                    role=required_role,
                    status=RegionStatus.CONFIRMED,
                    site_ids=(site.site_id,),
                    evidence_ids=(frame.image_path,),
                    confidence=assessment.confidence,
                    reason=assessment.reason,
                )
                self._log("agent", "explore_region_confirmed", f"role={required_role} site_id={site.site_id}")
                return self._publish(entities=entities)

            # 未确认：记会话失败（按语义角色累计），达上限停止遍历
            self._failures.append(
                ExplorationFailure(role=required_role, site_id=site.site_id, reason=assessment.reason)
            )
            tried.append(site.site_id)
            self._log("agent", "explore_site_failed", f"site_id={site.site_id} reason={assessment.reason}")
            if assessment.status is RegionStatus.CANDIDATE:
                last_candidate_reason = assessment.reason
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
        return self._publish(entities=last_entities)

    async def capture_at_current(self, *, site: ObservationSite, stage: str, session_id: str) -> ObservationSnapshot:
        """读当前位姿采一帧并检测：不移动、不评估、不发布。

        供单步链路（托盘槽侧/复检）复用唯一采图入口并统一分配 revision；采得的
        帧计入会话累计观测。session_id 与当前会话不符抛 ValueError（显式错误，
        不兜底隐式重置）。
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

    def snapshot(self, session_id: str) -> ExplorationSnapshot | None:
        """当前会话最后发布的探索快照；session 不符（含未绑定）返回 None。"""
        if session_id != self._session_id:
            return None
        return self._published

    # ─── 内部编排 ───

    def _reset(self, session_id: str) -> None:
        """绑定新会话并清空全部探索状态（一局一个 session）。"""
        self._session_id = session_id
        self._regions = {}
        self._failures = []
        self._observations = []
        self._revision = 1
        self._published = None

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

    def _assess_frame(
        self, role: str, frame: ObservationSnapshot
    ) -> tuple[RegionAssessment, tuple[TraySlotObservation | BlockObservation, ...]]:
        """按 role 分发单帧评估，返回 (评估结论, 本帧实体集)。"""
        if role == "tray_area":
            return self._assess_tray_frame(frame)
        if role == "block_area":
            return self._assess_block_frame(frame)
        if role in ("task_card_1", "task_card_2"):
            # 帧未预检 → unresolved 是预期行为（预检由任务卡链路填充）
            return assess_task_card(frame, expected_task=role), ()
        raise ValueError(f"未知观察角色: {role}")

    def _assess_tray_frame(
        self, frame: ObservationSnapshot
    ) -> tuple[RegionAssessment, tuple[TraySlotObservation | BlockObservation, ...]]:
        """托盘区评估：基线未建走 bootstrap 直接评估；基线已建先统一归类。"""
        if not self._workspace.tray_constellation():
            assessment = assess_tray_area(frame, None)
            # bootstrap 实体集 = 帧内六槽色的直接观测（纯块色 T_CYAN 式世界候选
            # 不进 bootstrap 实体集，防污染基线；六槽色口径复用 TRAY_SLOT_COLORS）
            entities: tuple[TraySlotObservation | BlockObservation, ...] = tuple(
                slot
                for slot in frame.tray_slots
                if slot.source in _BOOTSTRAP_SLOT_SOURCES and slot.color in TRAY_SLOT_COLORS
            )
            return assessment, entities
        classification = self._classify(frame)
        return assess_tray_area(frame, classification), classification.slots + classification.blocks

    def _assess_block_frame(
        self, frame: ObservationSnapshot
    ) -> tuple[RegionAssessment, tuple[TraySlotObservation | BlockObservation, ...]]:
        """物块区评估：基线已建先归类（槽位排除校验），否则直接评估。"""
        if self._workspace.tray_constellation():
            assessment = assess_block_area(frame, self._classify(frame))
        else:
            assessment = assess_block_area(frame, None)
        # 块区世界实体归多目测量，本路径不建实体
        return assessment, ()

    def _classify(self, frame: ObservationSnapshot):
        """统一场景归类入参组装（像素候选经 candidates_by_color 按色分组）。"""
        return classify_scene_candidates(
            color_candidates=candidates_by_color(frame.color_candidates),
            tray_slots=frame.tray_slots,
            workspace=self._workspace,
            snapshot=frame,
        )

    def _role_failure_count(self, role: str) -> int:
        """该 role 的会话累计失败次数（跨多次 discover 保留）。"""
        return sum(1 for failure in self._failures if failure.role == role)

    def _publish(self, *, entities: tuple[TraySlotObservation | BlockObservation, ...]) -> ExplorationSnapshot:
        """组装当前探索快照并发布（消耗一个 revision；固连关系不镜像恒空）。"""
        snapshot = ExplorationSnapshot(
            session_id=self._session_id,
            revision=self._revision,
            regions=tuple(self._regions.values()),
            observations=tuple(self._observations),
            entities=entities,
            relations=(),
            failures=tuple(self._failures),
        )
        self._revision += 1
        self._published = snapshot
        self._workspace.publish_exploration(snapshot)
        return snapshot


__all__ = ["ObservationExplorer"]
