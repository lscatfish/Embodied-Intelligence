# SPDX-License-Identifier: Apache-2.0
"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次“定位托盘 → 定位方块 →
抓取放置 → 复检并更新世界状态”，调用方只负责会话、播报和失败策略。

槽侧链路（issue #1333 W3b v2 + #1331 W6/#1358）：``_locate_tray``/``_confirm_placement``
均改调 ``explorer.observe_at_current`` 走完整观察管线（采帧 → 归类 → 关联 →
workspace 帧级原子提交 → 发布不可变快照），本模块只消费发布快照，不再自行
capture_at_current + 归类。槽侧定位：同色候选择主（先验最近）→
workspace.follow_trigger 三信号判定 → 无触发直用观测、有触发交
BoardPoseFollower.resolve_from_classification 单口裁决（follower 已收缩为消费
「板先拟合」分类的目标槽裁决适配器）；无先验且同色候选不唯一 = 无可行托盘裁决
返回 TRAY_POSE_UNCERTAIN（不再取首个兜底）。复检：单帧板状态检查，不触发方块
高度双目重测（块测量只发生在抓取前的 _measure_block）。

板跟随裁决须在观测坐标上拟合整板刚体——发布分类的六槽槽观测在超槽匹配容差的
板动下会以恒等变换把缺测槽传播回基线（assessment 当前整板变换为恒等，issue
#1331 W4 后续批次接入快照变换字段后改进），丢失观测位置；因此触发裁决消费发布
快照携带的观测帧（ExplorationSnapshot.observations 末帧）槽观测，观察链已先于
裁决完成该帧的 workspace 状态提交（见 ``_follower_classification`` docstring）。

复检四档（#1333 复检重定义）：槽位预测 = 发布槽实体，块色候选 = 发布块观测
（active_blocks）——档 1 槽位容差内有预期色候选 = CONFIRMED；档 2 看不到块色
候选（推定遮挡）= INDETERMINATE，不撤销关系不播报；档 3 显著偏离 = ANOMALOUS
（步仍成功，关系标异常）；档 4 偏离超滑出口径 = ANOMALOUS + 滑出排除集写入
（档 3/4 的 mark_relation_anomalous/record_slideout_exclusion 属动作后显式维护
接口，issue #1331 §5 保留）。

拍摄路径换序（issue #188）：复检后臂停在 target 侧，新序“先托盘后物块”：
原地拍托盘（已在观察位则跳过 goto）→ 去物块区拍块 → 原地抓取 → 放置 → 复检。
失败顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.observation.assessment import SLOT_MATCH_TOLERANCE_M
from embodied_agent.agent.observation.models import BlockObservation, ExplorationSnapshot, SceneClassification
from embodied_agent.agent.observation.sites import AREA_CANDIDATE_ROLES, ObservationSiteStore
from embodied_agent.agent.workspace import BoardAbortReason, BoardFollowAction, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import BlockMeasurement, ObservationSnapshot, TrayObject, TraySlotObservation
from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.colors import to_en, to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.multiview import MultiViewHeightMeasurement
    from embodied_agent.vision.service import VisionService

# 观察位跳过阈值（米）：当前位姿与目标点位距离小于它则已在观察位，跳过 goto
OBS_SKIP_TOLERANCE_M = 0.02

# 复检「滑出」判定距离（米）：块色候选距预测槽位超过它判滑出（槽外），否则判
# 偏离（槽内/近槽错误位置）。未校准，口径 = 槽外/滑出判定距离，#1351 实测后调
_SLIDEOUT_M = 0.15


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    INDETERMINATE = "indeterminate"
    # 复检异常（偏离/滑出，#1333 复检四档 3/4）：步仍成功，关系标异常
    ANOMALOUS = "anomalous"


class AssemblyStepFailure(Enum):
    """可预期的单步失败，策略由上层任务决定。"""

    TRAY_OCCUPIED = "tray_occupied"
    BLOCK_NOT_FOUND = "block_not_found"
    TRAY_NOT_FOUND = "tray_not_found"
    # 板位姿跟随裁决中止（issue #273）：误识别现形 / 位姿不可重建，不放置不毒化
    TRAY_POSE_UNCERTAIN = "tray_pose_uncertain"
    # 逐实例高度测量未确定（issue #1332）：多目质量闸未过/失败次数达上限，
    # 不退回单目或历史高度，动作不执行
    HEIGHT_UNRESOLVED = "height_unresolved"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果（失败判定 = failure is not None）。

    复检 ANOMALOUS 时步仍成功（failure=None），anomaly_reason 给出
    deviation（显著偏离）/ slideout（滑出槽外）细分，供任务层播报。
    """

    task: AssemblyTask
    block_selection: BlockMeasurement | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：BoardAbortReason 枚举成员（issue #390 枚举化）
    abort_reason: BoardAbortReason | None = None
    anomaly_reason: Literal["deviation", "slideout"] | None = None


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace/log/cancel 五个
    窄依赖 + sites（观察点配置，驱动观察位移动与多目候选位）/explorer（单步
    采图唯一 I/O 编排）/follower（板跟随裁决，触发时必接线——None 且触发 =
    装配错误显式抛出）/multiview（块测量唯一来源，生产恒接线）。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        sites: ObservationSiteStore,
        explorer: ObservationExplorer,
        config: AppConfig | None = None,
        follower: BoardPoseFollower | None = None,
        multiview: MultiViewHeightMeasurement | None = None,
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel
        # config 缺省 None = 不下压（旧测试边界；生产恒接线）
        self._config = config
        self._sites = sites
        self._explorer = explorer
        self._follower = follower
        # 多目逐实例高度测量（issue #1332）：块测量/叠放承载面测量的唯一来源，
        # 生产恒接线（registry 工厂）
        self._multiview = multiview

    async def execute(self, task: AssemblyTask, *, motion, session_id: str) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。

        session_id 由调用方（任务层）传入，一局一个——单步采帧（槽侧/复检）
        经 explorer 计入同一探索会话。
        """
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        # 叠放判定（issue #1332 决议 19）：显式 target_kind=block 指令走叠放
        # （承载面 = 该已放置块顶面，放置前当前重新多目观测）；槽目标维持
        # 占用跳过语义（同槽重复放置是误指令，不是叠放）
        if task.target_kind != "block" and self._workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_OCCUPIED)
        support_color = target_color if task.target_kind == "block" else None

        # 先托盘后物块（issue #188）：上一步复检后臂在 target 侧，原地拍托盘
        site = self._main_site("target")
        await self._goto_area_obs("target", motion)
        support_measurement: BlockMeasurement | None = None
        tray: TrayObject | None = None
        if support_color is not None:
            # 叠放路径：承载块顶面重新多目观测（不沿用旧测量或原放置坐标）
            support_measurement = await self._measure_block(support_color, motion, area="target", session_id=session_id)
            self._cancel.checkpoint()
            if support_measurement is None:
                return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)
        else:
            outcome = await self._locate_tray(target_color, site=site, session_id=session_id, task=task)
            self._cancel.checkpoint()
            if isinstance(outcome, AssemblyStepResult):
                return outcome
            tray = outcome

        await self._goto_area_obs("source", motion)
        block_measurement = await self._measure_block(block_color, motion, area="source", session_id=session_id)
        self._cancel.checkpoint()
        if block_measurement is None:
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)

        # 抓放高度组装单点收口（issue #637 → #1332 逐实例化）：抓取 z = 当前
        # 实例顶面接触 Z − 下压（多目测量，无全局块高）；入槽 z = 槽面 + 本实例
        # 高度；叠放 z = 承载实例顶面 + 本实例高度；下压量由弹簧吸收（安全余量）
        pick_target = self._vision.build_pick_target(
            block_measurement, press_m=self._config.grip_press_m if self._config is not None else 0.0
        )
        await motion.pick_block(pick_target)
        self._cancel.checkpoint()
        if support_measurement is not None:
            place_target = self._vision.build_place_on_block_target(support_measurement, block_measurement)
            # 叠放无槽位补偿路由（承载面是方块顶面，不是托盘槽）
            await motion.place_block(place_target)
        else:
            assert tray is not None
            place_target = self._vision.build_place_in_slot_target(tray, block_measurement)
            # tray_key 路由自动补偿层 B（issue #265）；缺省行为与无补偿时完全一致
            await motion.place_block(place_target, tray_key=WorkspaceObject.tray(target_color).constellation_key)
        self._cancel.checkpoint()

        # 固连关系建立（issue #1333 grilling 4/7）：单步落槽即写 block_on_slot；
        # 复检异常（ANOMALOUS）只标异常不撤销——仍占槽（目标位不再被后续步骤
        # 触碰），anomalous 不进排除集（位置不可信，写入即毒化「就近已放置排除」）
        slot_key = WorkspaceObject.tray(target_color).constellation_key
        self._workspace.record_block_on_slot(
            instance_id=block_measurement.instance_id,
            slot_id=slot_key,
            reason="placement_action",
        )
        # 实例色登记（placement_of/placed_blocks 派生依赖；探索快照发布之外的
        # 装配路径登记点）
        self._workspace.register_instance_color(block_measurement.instance_id, to_en(block_color))

        confirmation, anomaly_reason = await self._confirm_placement(
            block_color,
            target_color,
            site=site,
            session_id=session_id,
            motion=motion,
            slot_key=slot_key,
            instance_id=block_measurement.instance_id,
        )
        return AssemblyStepResult(
            task=task,
            block_selection=block_measurement,
            confirmation=confirmation,
            failure=None,
            anomaly_reason=anomaly_reason,
        )

    async def _locate_tray(
        self, target_color: str, *, site, session_id: str, task: AssemblyTask
    ) -> TrayObject | AssemblyStepResult:
        """槽侧链路（#1331 W6）：单帧观察 → 同色择主 → 触发裁决。

        经 ``explorer.observe_at_current`` 走完整观察管线（采帧 → 归类 → 关联 →
        workspace 帧级原子提交 → 发布快照），workspace 状态提交只经观察链；本方法
        只消费发布快照携带的观测证据（``ExplorationSnapshot.observations`` 末帧），
        不再自行 capture_at_current + 归类。返回目标 TrayObject；无可行托盘/裁决
        中止返回携带失败码的 AssemblyStepResult。

        无先验且同色候选不唯一 = 目标不唯一、无可行托盘裁决（#1331 §6）：返回
        TRAY_POSE_UNCERTAIN（abort_reason=NO_PRIOR），不再取首个候选兜底。
        """
        snapshot = await self._explorer.observe_at_current(
            site=site, stage="tray_locate", session_id=session_id, roles=("tray_area",)
        )
        frame = self._observed_frame(snapshot)
        same_color = [slot for slot in frame.tray_slots if slot.color == to_en(target_color)]
        if not same_color:
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_NOT_FOUND)
        priors = self._workspace.prior_positions(WorkspaceObject.tray(target_color))
        if priors:
            primary = min(same_color, key=lambda slot: math.dist(slot.center_xy_m, priors[0]))
        elif len(same_color) > 1:
            # 无先验且同色候选不唯一：无可行托盘裁决（不再取首个兜底，issue #1331 §6）
            return AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                abort_reason=BoardAbortReason.NO_PRIOR,
            )
        else:
            primary = same_color[0]
        trigger = self._workspace.follow_trigger(
            target_color,
            primary.center_xy_m,
            primary.frame_angle_deg,
            available_count=len(same_color),
        )
        if trigger is None:
            return self._tray_object(primary, frame, target_color)
        follower = self._follower
        if follower is None:
            raise RuntimeError("板跟随触发但未接线 BoardPoseFollower（生产恒接线）")
        adjudication = await follower.resolve_from_classification(
            target_color=target_color,
            classification=self._follower_classification(frame),
        )
        if adjudication.action is BoardFollowAction.ABORT:
            return AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                abort_reason=adjudication.reason,
            )
        tray = adjudication.tray
        assert tray is not None  # FOLLOW 裁决必有目标托盘
        return self._tray_at_floor_z(tray)

    async def _confirm_placement(
        self,
        block_color: str,
        target_color: str,
        *,
        site,
        session_id: str,
        motion,
        slot_key: str,
        instance_id: str,
    ) -> tuple[PlacementConfirmation, Literal["deviation", "slideout"] | None]:
        """复检四档（#1333 复检重定义；同色不可判定走旧捷径不采帧）。

        档 1 槽位容差内有预期色候选 → CONFIRMED；档 2 看不到块色候选（推定
        遮挡）→ INDETERMINATE，不撤销关系不播报；档 3/4 显著偏离/滑出 →
        ANOMALOUS（步仍成功，调用方 failure=None），关系标异常，滑出档另写
        排除集。返回 (确认结论, 异常细分)。

        单帧板状态检查（#1331 W6）：经 ``observe_at_current`` 走完整观察管线并只
        消费发布快照——槽位预测 = 发布槽实体、块色候选 = 发布块观测，不触发方块
        高度双目重测（块测量只发生在抓取前的 ``_measure_block``，本复检不复测）。
        """
        if block_color == target_color:
            return PlacementConfirmation.INDETERMINATE, None
        await self._goto_area_obs("target", motion, reobserve=True)
        with image_stage_scope(
            self._vision, TaskImageStage("placement_check", block_color=block_color, target_color=target_color)
        ):
            snapshot = await self._explorer.observe_at_current(
                site=site, stage="placement_check", session_id=session_id, roles=("tray_area",)
            )
            # 槽位预测 = 发布分类槽实体（六槽完整；缺失 = 调用序破坏，显式报错不兜底）
            predicted = next((slot for slot in snapshot.entities_for("tray_area") if slot.slot_id == slot_key), None)
            if predicted is None:
                raise RuntimeError(
                    f"场景归类缺失槽 {slot_key}（应六槽完整；托盘基线未建立或已损坏，"
                    "单步执行前必须完成 explorer bootstrap）"
                )
            # 块色候选 = 发布块观测（含槽上方块标记与独立块；中心缺省候选不参与距离判定）
            block_candidates = [
                block for block in snapshot.active_blocks(color=to_en(block_color)) if block.center_xy_m is not None
            ]
            in_tolerance = [
                block
                for block in block_candidates
                if math.dist(block.center_xy_m, predicted.center_xy_m) <= SLOT_MATCH_TOLERANCE_M
            ]
            if in_tolerance:
                return PlacementConfirmation.CONFIRMED, None  # 档 1：槽上有预期色候选
            if not block_candidates:
                return PlacementConfirmation.INDETERMINATE, None  # 档 2：看不到且推定遮挡
        # 档 3/4：显著偏离 / 滑出（步仍成功）
        nearest = min(block_candidates, key=lambda block: math.dist(block.center_xy_m, predicted.center_xy_m))
        distance = math.dist(nearest.center_xy_m, predicted.center_xy_m)
        anomaly_reason: Literal["deviation", "slideout"] = "slideout" if distance > _SLIDEOUT_M else "deviation"
        self._workspace.mark_relation_anomalous(instance_id=instance_id, reason=f"placement_check_{anomaly_reason}")
        if anomaly_reason == "slideout":
            self._workspace.record_slideout_exclusion(nearest.center_xy_m, reason="placement_check_slideout")
        self._log(
            "agent",
            "placement_anomaly",
            f"{block_color}方块复检异常（{anomaly_reason}，距{target_color}预测槽位 "
            f"{distance * 1000.0:.0f}mm），证据帧 {self._observed_frame(snapshot).image_path}",
        )
        return PlacementConfirmation.ANOMALOUS, anomaly_reason

    def _observed_frame(self, snapshot: ExplorationSnapshot) -> ObservationSnapshot:
        """发布快照携带的观测帧（观察链已消费并提交后的证据帧，只查询不归类）。

        单帧观察管线每次调用发布一帧；取末帧即本次观察的原始证据。
        """
        if not snapshot.observations:
            raise RuntimeError("探索快照无观测帧（observe_at_current 未发布帧？）")
        return snapshot.observations[-1]

    def _follower_classification(self, frame: ObservationSnapshot) -> SceneClassification:
        """板跟随裁决入参分类：以观测帧槽观测构建（见 ``_locate_tray`` docstring）。

        follower 是消费「板先拟合」分类的目标槽裁决适配器，板跟随须在观测坐标上
        拟合整板刚体；发布分类的六槽槽观测在超槽匹配容差的板动下会把缺测槽以
        恒等变换传播回基线（assessment 整板变换当前恒等），丢失观测位置。此处以
        当前观测帧的槽观测（全色候选）作为裁决入参槽集——观察链已在上游完成该帧
        归类与 workspace 提交，本方法只做裁决入参组装，不重跑归类。
        """
        return SceneClassification(
            slots=tuple(frame.tray_slots),
            blocks=(),
            status="ok",
            reason="板跟随裁决入参（观测帧槽观测，未重跑归类）",
        )

    def _tray_at_floor_z(self, tray: TrayObject) -> TrayObject:
        """补全槽底接触高度（#1331 W6/#1358）：板跟随裁决的 TrayObject 候选缺
        槽底接触高度（z=0，follower 只从槽观测取 x/y/angle），消费发布分类后由
        本步按 ``_tray_object`` 同口径补全（槽底平面存档）。"""
        z = self._vision.slot_floor_touch_z()
        if z is None:
            raise RuntimeError(
                "槽底接触高度未存档（槽底平面未标定在采帧时即抛 PlaneNotCalibratedError，此处为不变量守卫）"
            )
        return TrayObject(
            x=tray.x,
            y=tray.y,
            z=z,
            angle=tray.angle,
            capture_pose=tray.capture_pose,
            color=tray.color,
        )

    def _tray_object(self, slot_obs: TraySlotObservation, frame: ObservationSnapshot, color_zh: str) -> TrayObject:
        """槽观测 → 抓放链路消费的 TrayObject：z 统一取槽底接触高度（与
        detect_trays 存档平面口径一致，issue #1332 平面基准）。"""
        z = self._vision.slot_floor_touch_z()
        if z is None:
            raise RuntimeError(
                "槽底接触高度未存档（槽底平面未标定在采帧时即抛 PlaneNotCalibratedError，此处为不变量守卫）"
            )
        return TrayObject(
            x=slot_obs.center_xy_m[0],
            y=slot_obs.center_xy_m[1],
            z=z,
            angle=slot_obs.frame_angle_deg or 0.0,
            capture_pose=frame.capture_pose,
            color=color_zh,
        )

    async def _measure_block(
        self, color: str, motion, *, area: Literal["source", "target"], session_id: str
    ) -> BlockMeasurement | None:
        """多目逐实例高度测量（issue #1332）：候选观察位状态机返回 BlockMeasurement。

        质量闸未过/失败次数达上限/静止或身份不一致 → None（调用方按
        HEIGHT_UNRESOLVED 失败，不退回单目/样例/历史高度）。源区测量带已放置
        排除集（20mm 消歧同语义）。

        测量身份由请求实例提供（#1340-H3/#1360 入口改为 canonical instance）：
        ``_explorer_instance`` 取观察链已确认的同色实例作完整请求（多目只测量
        不拥有身份）；多目返回 inconsistent 时本方法同样返回 None（身份/移动
        重观测归 B4 #1362 完整接管，本模块暂存）。
        """
        multiview = self._multiview
        if multiview is None:
            raise RuntimeError("装配步未接线多目测量服务（MultiViewHeightMeasurement）")
        station_names = self._station_names(area)
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=color)):
            measurement = await multiview.measure_instance(
                instance=self._explorer_instance(color, session_id),
                waypoint=station_names[0],
                stations=station_names,
                motion=TaskMotionMultiviewAdapter(motion, self._robot, area=area),
                exclude_near=list(self._workspace.placed_exclusions()) if area == "source" else (),
            )
        if measurement.quality.status != "valid":
            self._log(
                "agent",
                "multiview_height_failed",
                f"{color} 块高度测量未过质量闸（{measurement.quality.status}，"
                f"异常 {measurement.quality.failure_count} 次），本步不执行",
            )
            return None
        return measurement

    def _explorer_instance(self, color: str, session_id: str) -> BlockObservation:
        """从 Explorer 当前会话实例取该色实例作测量请求身份（观察链 canonical instance）。

        只消费发布快照公开查询（``active_blocks``）；无当前会话或该色无已确认
        实例时构造临时实例值对象（B4 #1362 完整接管前的暂存路径：只提供身份
        容器与位置提示，center_xy_m=None = 无位置先验，多目按无 hint 消歧）。
        """
        snapshot = self._explorer.snapshot(session_id)
        if snapshot is not None:
            for block in snapshot.active_blocks(color=to_en(color)):
                return block
        return BlockObservation(
            instance_id=f"step-temp-{session_id[:8]}-{to_en(color).lower()}",
            color=to_en(color),
            size_mm=top_size_mm_for(color),
            center_xy_m=None,
            top_contact_z_m=None,
            angle_deg=None,
            region_roles=(),
            evidence_ids=(),
        )

    def _station_names(self, area: Literal["source", "target"]) -> list[str]:
        """本区候选观察位序列（主观察位 + 同角色其余观察点，issue #1332 多目换位）。"""
        sites = self._sites.sites_for(AREA_CANDIDATE_ROLES[area])
        if not sites:
            raise RuntimeError(f"{area} 区无可用观察点（生产配置三主位恒存在，显式错误不兜底）")
        names = [sites[0].waypoint]
        names.extend(site.waypoint for site in sites[1:] if site.waypoint not in names)
        return names

    def _main_site(self, area: Literal["source", "target"]):
        """本区主观察点（sites_for 首个；无可用观察点显式报错）。"""
        sites = self._sites.sites_for(AREA_CANDIDATE_ROLES[area])
        if not sites:
            raise RuntimeError(f"{area} 区无可用观察点（生产配置三主位恒存在，显式错误不兜底）")
        return sites[0]

    async def _goto_area_obs(self, area: Literal["source", "target"], motion, *, reobserve: bool = False) -> None:
        """移动到本区主观察位（sites store 驱动）。

        主位是标准区观察航点时沿用运动流专用观察位动作（复用其档位/姿态语义，
        target 区复测用 reobserve_target）；否则走先验采样动作（任意站位设计）。
        """
        waypoint = self._main_site(area).waypoint
        if waypoint == (SOURCE_AREA_OBS if area == "source" else TARGET_AREA_OBS):
            if area == "source":
                move = motion.move_to_source_observation
            else:
                move = motion.reobserve_target if reobserve else motion.move_to_target_observation
        else:
            move = (
                (lambda: motion.sample_source_prior(waypoint))
                if area == "source"
                else (lambda: motion.sample_target_prior(waypoint))
            )
        await self._goto_obs(waypoint, move)

    async def _goto_obs(self, waypoint: str, move) -> None:
        """移动到观察位；当前已在该点位（位置容差内）则跳过运动（issue #188）。

        保持正式任务既有兼容语义；严格调试流程会在运动前预检点位。
        """
        target = self._robot.waypoint_pose(waypoint)
        if target is not None:
            pose = await self._robot.get_pose()
            if math.dist((pose.x, pose.y, pose.z), (target.x, target.y, target.z)) < OBS_SKIP_TOLERANCE_M:
                self._log("robot", "obs_skip", f"已在观察位 {waypoint}，跳过 goto")
                return
        await move()
