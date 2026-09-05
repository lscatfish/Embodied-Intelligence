# SPDX-License-Identifier: Apache-2.0
"""开局高度建档与按需补测编排对象（issue #1340 H4 / #1361）。

``BlockHeightCatalogBuilder`` 是开局扫描与按需补测的唯一 I/O 编排者：任务二
解析完成后、正式装配前，复用 ``ObservationExplorer.survey()`` 扫描全部
block_area 观察点并依靠全局关联合并同一物理实例；对每个可见实例调用
``MultiViewHeightMeasurement.measure_instance()`` 建档，视觉记录写入
``BlockHeightService``（会话状态唯一拥有者，本模块不持有任何跨会话状态）。

只编排 I/O，不做三角化数学（那是 multiview 的）、不复制关联逻辑（那是
explorer 的）。单实例失败只进 ``unresolved`` 清单，不连坐；测量出现身份/静止
失败（``status=inconsistent``）时重观测消费 #1331 轨迹事件（经
``service.apply_transitions``：身份无法连续证明的歧义事件使旧记录失效，
同实例 moved/reappeared 保高，#1397），新实例重新建档；按需补测
``ensure_instance`` 供抓取前对缺档/失效实例补测（B4 #1362 步骤接入）。

motion flow 生命周期绑定单局任务，经 ``build``/``ensure_instance`` 调用点注入
（与 explorer 一致，不进构造期依赖）；multiview 的运动端口由
``multiview_motion_factory`` 构造期注入（组合根以
``TaskMotionMultiviewAdapter(motion, robot, area="source")`` 接线，本模块不
持有 robot、不重复适配逻辑）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from embodied_agent.agent.context import CancellationGuard
from embodied_agent.agent.height.models import BlockHeightRecord, HeightRecordState
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.models import BlockObservation, ExplorationSnapshot
from embodied_agent.agent.observation.sites import ObservationSiteStore
from embodied_agent.vision.models import BlockMeasurement, ObservationSite
from embodied_agent.vision.multiview import CalibrationInstance, MeasurableInstance, MultiViewHeightMeasurement
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.colors import to_zh

# 开局建档阶段的探索 stage 标记（survey/observe_at_current 共用，证据图展示口径）
_HEIGHT_CATALOG_STAGE = "height_catalog"


@dataclass(frozen=True)
class HeightBuildReport:
    """一次开局建档的汇总报告（值对象；服务会话快照才是逐实例状态唯一事实源）。

    attempted：本次进入测量队列的实例；valid：建档为 VALID 视觉记录的实例；
    unresolved：测量失败待补测的实例（含重观测次数耗尽）；身份失效的实例
    只进 attempted（其记录在 service 中为 INVALIDATED）；evidence 为全部有效
    建档追加的证据 ID。
    """

    session_id: str
    attempted_instance_ids: tuple[str, ...]
    valid_instance_ids: tuple[str, ...]
    unresolved_instance_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]


class BlockHeightCatalogBuilder:
    """开局扫描与按需补测 I/O 编排者（构造窄依赖全部注入，不做全局单例）。

    职责边界（验收硬约束）：只编排 I/O——不做三角化数学（multiview）、不持有
    跨会话状态（service）、不复制关联逻辑（explorer）。会话状态唯一拥有者是
    ``BlockHeightService``，本模块经其公开接口读写。
    """

    def __init__(
        self,
        *,
        explorer: ObservationExplorer,
        multiview: MultiViewHeightMeasurement,
        heights: BlockHeightService,
        vision: VisionService,
        sites: ObservationSiteStore,
        cancel: CancellationGuard,
        log: Callable[[str, str, str], None],
        multiview_motion_factory: Callable[[object], object],
        max_reobserve_attempts: int = 3,
    ) -> None:
        self._explorer = explorer
        self._multiview = multiview
        self._heights = heights
        self._vision = vision
        self._sites = sites
        self._cancel = cancel
        self._log = log
        # 任务 motion flow → 多目运动端口适配（组合根用 TaskMotionMultiviewAdapter 接线）
        self._multiview_motion_factory = multiview_motion_factory
        self._max_reobserve_attempts = max_reobserve_attempts

    # ─── 开局建档 ───

    async def build(self, *, session_id: str, motion) -> HeightBuildReport:
        """开局扫描全部 block_area 观察点并逐实例建档（任务二解析后、装配前调用）。

        顺序固定：survey 扫描 → 消费快照轨迹事件（身份无法连续证明的歧义事件
        使旧记录失效，重扫场景）→ 对每个可见实例测量建档；单实例失败只进
        unresolved 清单，不连坐整局。
        """
        self._cancel.checkpoint()
        self._log("agent", "height_catalog_start", f"session={session_id}")
        snapshot = await self._explorer.survey(
            session_id=session_id,
            required_role="block_area",
            stage=_HEIGHT_CATALOG_STAGE,
            motion=motion,
        )
        if snapshot.transitions:
            self._heights.apply_transitions(session_id=session_id, transitions=snapshot.transitions)
        blocks = snapshot.active_blocks()
        self._log("agent", "height_catalog_surveyed", f"visible={len(blocks)}")

        attempted: list[str] = []
        valid: list[str] = []
        unresolved: list[str] = []
        evidence: list[str] = []
        for block in blocks:
            self._cancel.checkpoint()
            attempted.append(block.instance_id)
            record = await self._measure_with_recovery(block, session_id=session_id, motion=motion)
            if record is None:
                unresolved.append(block.instance_id)
                self._log("agent", "height_instance_unresolved", f"{block.color} {block.instance_id}")
                continue
            if record.state is not HeightRecordState.VALID:
                unresolved.append(record.instance_id)
                self._log("agent", "height_instance_unresolved", f"{record.color} {record.instance_id}")
                continue
            valid.append(record.instance_id)
            evidence.extend(record.evidence_ids)
            self._log("agent", "height_instance_measured", f"{record.color} {record.instance_id}")
        return HeightBuildReport(
            session_id=session_id,
            attempted_instance_ids=tuple(attempted),
            valid_instance_ids=tuple(valid),
            unresolved_instance_ids=tuple(unresolved),
            evidence_ids=tuple(evidence),
        )

    # ─── 按需补测 ───

    async def ensure_instance(self, *, session_id: str, instance_id: str, motion) -> BlockHeightRecord:
        """抓取前按需补测：已有当前有效视觉档案不重复多目，否则定位并重新建档。

        目标实例必须仍存在于观察链会话（canonical instance）。实例缺失时先单帧
        重观测并消费轨迹事件，再测量；观察链中找不到目标实例抛 ValueError
        （调用方应先用 #1331 单帧定位到当前唯一实例再补测）。

        计数口径（#1374）：实际进入补测测量分支（``_valid_record_for`` 返回 None
        且发起新测量）计 1 次补测；已有 VALID 档案直接返回、观察链找不到实例抛
        ValueError（未发起测量）均不计。
        """
        self._cancel.checkpoint()
        record = self._valid_record_for(session_id, instance_id)
        if record is not None:
            self._log("agent", "height_ensure_skipped", f"{instance_id} 已有有效档案")
            return record
        snapshot = self._explorer.snapshot(session_id)
        instance = snapshot.block_for(instance_id) if snapshot is not None else None
        if instance is None:
            obs = await self._explorer.observe_at_current(
                site=self._main_site(),
                stage=_HEIGHT_CATALOG_STAGE,
                session_id=session_id,
                roles=("block_area",),
            )
            if obs.transitions:
                self._heights.apply_transitions(session_id=session_id, transitions=obs.transitions)
            instance = obs.block_for(instance_id)
        if instance is None:
            raise ValueError(f"观察链中找不到实例 {instance_id} 的当前观测，无法补测（请先经观察链定位当前实例）")
        self._heights.record_remeasure(
            session_id=session_id,
            instance_id=instance_id,
            color=instance.color,
            kind="remeasure",
        )
        rebuilt = await self._measure_with_recovery(instance, session_id=session_id, motion=motion)
        if rebuilt is None:
            raise RuntimeError(f"实例 {instance_id} 补测失败（重观测次数耗尽），请稍后重试")
        return rebuilt

    # ─── 消歧探测（#1339 W4 决议七：多目只解决当前候选身份，不覆盖高度档案） ───

    async def probe_candidate_top(
        self,
        *,
        session_id: str,
        color: str,
        center_xy_m: tuple[float, float],
        motion,
    ) -> BlockMeasurement | None:
        """消歧专用单候选顶面探测（#1339 W4 决议七）：多目测一次顶面接触高度。

        一次性判别测量：不写 service 记录、不建档案、不计补测/重建数（决议八：
        只解决当前候选身份，不覆盖稳定高度档案）。候选附近构建临时
        ``MeasurableInstance``（instance_id=``probe:<uuid4>``，size_mm=
        ``top_size_mm_for(color)``、center_xy_m=候选位置）——instance_id 是测量
        请求的身份容器（``measure_instance`` 只测量不生成身份，#1360），探测不
        产生 canonical 实例、不登记实例色。exclude_near 留空（调用方已定位到
        候选本身）。测量返回 None = 探测失败（多目失败/质量闸不过——由调用方按
        unresolved 处理，不重试不兜底）。
        """
        self._cancel.checkpoint()
        instance = CalibrationInstance(
            instance_id=f"probe:{uuid4().hex}",
            color=color,
            size_mm=top_size_mm_for(color),
            center_xy_m=center_xy_m,
        )
        measurement = await self._measure_at_stations(instance, motion=motion)
        if measurement.quality.status != "valid" or measurement.top_contact_z_m is None:
            return None
        return measurement

    # ─── 内部编排 ───

    async def _measure_with_recovery(
        self,
        instance: BlockObservation,
        *,
        session_id: str,
        motion,
    ) -> BlockHeightRecord | None:
        """对单个实例建档：身份/静止失败（inconsistent）时重观测换新实例重测。

        有效结果立即 ``record_multiview``（VALID）；多目失败次数达上限返回
        UNRESOLVED 记录；重观测次数耗尽或无法唯一匹配新实例返回 None（进
        unresolved 清单，由抓取前补测兜底）。

        计数口径（#1374）：身份连续性失效后 ``_replacement_instance`` 成功换到
        替代新实例并重新建档计 1 次重建（记在替代后的新实例名下），且只在真正
        换到不同身份的替代实例（``current.instance_id != 上一实例``）时计——普通
        重观测/遮挡后轨迹未断、同 id 续测不计。开局 ``build()`` 与补测
        ``ensure_instance`` 共用本路径，重建不分开局/补测，一律计数；已有 VALID
        档案的 ensure_instance 不计数。计数挂钩时点为「替代实例建立」（保守口径，
        换实例后测量是否最终建档成功不计入判定）。
        """
        current = instance
        reobserves = 0
        while True:
            self._cancel.checkpoint()
            measurement = await self._measure_once(current, session_id=session_id, motion=motion)
            if measurement.quality.status == "valid":
                return self._heights.record_multiview(session_id=session_id, measurement=measurement)
            if measurement.quality.status != "inconsistent":
                # 多目失败次数达上限（unresolved 等）：登记 UNRESOLVED 记录，本实例结束不连坐
                return self._heights.record_multiview(session_id=session_id, measurement=measurement)
            # 身份/静止失败：重观测消费轨迹事件（旧记录失效），换新实例重新建档
            if reobserves >= self._max_reobserve_attempts:
                self._log("agent", "height_instance_reobserve_exhausted", f"{instance.instance_id} 重观测次数耗尽")
                return None
            reobserves += 1
            obs = await self._explorer.observe_at_current(
                site=self._main_site(),
                stage=_HEIGHT_CATALOG_STAGE,
                session_id=session_id,
                roles=("block_area",),
            )
            if obs.transitions:
                self._heights.apply_transitions(session_id=session_id, transitions=obs.transitions)
            previous = current
            current = self._replacement_instance(obs, previous)
            if current is None:
                self._log("agent", "height_instance_identity_lost", f"{instance.instance_id} 重观测后无法唯一匹配")
                return None
            # 只有真正换到不同身份的替代实例（身份连续性失效）才计一次重建——同色
            # 唯一候选可能是同 id 实例（轨迹未断的普通重观测/短暂遮挡），此时同实例
            # 续测不计数；计在替代后的新实例名下（#1374）
            if current.instance_id != previous.instance_id:
                self._heights.record_remeasure(
                    session_id=session_id,
                    instance_id=current.instance_id,
                    color=current.color,
                    kind="rebuild",
                )

    async def _measure_once(self, instance: MeasurableInstance, *, session_id: str, motion) -> BlockMeasurement:
        """对单个实例执行一次多目测量（带图片展示阶段标记）。"""
        return await self._measure_at_stations(instance, motion=motion)

    async def _measure_at_stations(self, instance: MeasurableInstance, *, motion) -> BlockMeasurement:
        """候选位序列一次性多目测量（build/ensure/probe 共用；motion 适配经构造
        注入的 ``multiview_motion_factory``，不复制适配逻辑）。"""
        stations = self._block_area_stations()
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=to_zh(instance.color))):
            return await self._multiview.measure_instance(
                instance=instance,
                waypoint=stations[0],
                stations=stations,
                motion=self._multiview_motion_factory(motion),
                exclude_near=(),
            )

    def _replacement_instance(
        self,
        snapshot: ExplorationSnapshot,
        previous: BlockObservation,
    ) -> BlockObservation | None:
        """重观测后取同色唯一当前实例作为新身份（旧实例已结束时的替换）。

        同色恰一个候选才续测（开局每色一块，移动后旧轨迹结束、新实例同色
        唯一）；无候选或多候选歧义返回 None（进 unresolved，不猜身份）。
        """
        same_color = snapshot.active_blocks(color=previous.color)
        if len(same_color) != 1:
            return None
        return same_color[0]

    def _valid_record_for(self, session_id: str, instance_id: str) -> BlockHeightRecord | None:
        """服务会话内该实例的当前 VALID 视觉记录（MULTIVIEW 唯一接受口径）。"""
        snap = self._heights.snapshot(session_id)
        for record in snap.records:
            if record.instance_id == instance_id and record.state is HeightRecordState.VALID:
                return record
        return None

    def _block_area_sites(self) -> tuple[ObservationSite, ...]:
        """block_area 可用观察点（enabled 过滤 + priority 升序，站点唯一入口）。"""
        sites = self._sites.sites_for("block_area")
        if not sites:
            raise RuntimeError("block_area 区无可用观察点（生产配置三主位恒存在，显式错误不兜底）")
        return sites

    def _main_site(self) -> ObservationSite:
        """block_area 主观察点（重观测/补测定位用）。"""
        return self._block_area_sites()[0]

    def _block_area_stations(self) -> list[str]:
        """block_area 候选观察位序列（主位 + 其余去重，多目换位用；Builder 唯一持有）。"""
        sites = self._block_area_sites()
        names = [sites[0].waypoint]
        names.extend(site.waypoint for site in sites[1:] if site.waypoint not in names)
        return names


__all__ = ["BlockHeightCatalogBuilder", "HeightBuildReport"]
