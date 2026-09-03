# SPDX-License-Identifier: Apache-2.0
"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次“定位托盘 → 定位方块 →
抓取放置 → 确认并更新世界状态”，调用方只负责会话、播报和失败策略。

拍摄路径换序（issue #188）：复测后臂停在 target 侧，旧序“先物块后托盘”让下一步
长途回 source 拍照、再去 target 拍照、再回 source 抓——每步多一次 target↔source 往返。
新序“先托盘后物块”：原地拍托盘（已在观察位则跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.tasks.assembly.prior import DEFAULT_TRAY_MAPPING_STATION
from embodied_agent.agent.workspace import BoardAbortReason, BoardFollowAction, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import BlockMeasurement, TrayObject
from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter
from embodied_agent.vision.service import VisionSelectionResult
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.colors import to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.observation_stations import StationProvider
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.multiview import MultiViewHeightMeasurement
    from embodied_agent.vision.service import VisionService

# 观察位跳过阈值（米）：当前位姿与目标点位距离小于它则已在观察位，跳过 goto
# （与建图站位去重 _STATION_DEDUP_M 同口径）
OBS_SKIP_TOLERANCE_M = 0.02

# 各区缺省观察位（示教点位, 标定属主）；首选观察位（issue #341）未设置时的回落；
# 目标区与建图主站位同一定义（单一事实来源），源区主观察位无其他消费者就地定义
_DEFAULT_STATIONS: dict[str, tuple[str, str]] = {
    "source": (SOURCE_AREA_OBS, SOURCE_AREA_OBS),
    "target": (DEFAULT_TRAY_MAPPING_STATION.waypoint, DEFAULT_TRAY_MAPPING_STATION.calibration_owner),
}


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


class AssemblyStepFailure(Enum):
    """可预期的单步失败，策略由上层任务决定。"""

    TRAY_OCCUPIED = "tray_occupied"
    BLOCK_NOT_FOUND = "block_not_found"
    TRAY_NOT_FOUND = "tray_not_found"
    PLACEMENT_FAILED = "placement_failed"
    # 板位姿跟随裁决中止（issue #273）：误识别现形 / 位姿不可重建，不放置不毒化
    TRAY_POSE_UNCERTAIN = "tray_pose_uncertain"
    # 逐实例高度测量未确定（issue #1332）：多目质量闸未过/失败次数达上限，
    # 不退回单目或历史高度，动作不执行
    HEIGHT_UNRESOLVED = "height_unresolved"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果（失败判定 = failure is not None）。"""

    task: AssemblyTask
    block_selection: BlockMeasurement | None = None
    tray_selection: VisionSelectionResult | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：BoardAbortReason 枚举成员（issue #390 枚举化）
    abort_reason: BoardAbortReason | None = None


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace/log/cancel 五个
    窄依赖；follower/searcher 为显式可选接线（None = 旧行为边界，检查原地守卫
    显式参数）。measurement（issue #673 归中双拍）同为可选接线：None = 三处
    测量现状单拍；接线后由其内部按开关与归中前提决定双拍/单拍。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        config: AppConfig | None = None,
        follower: BoardPoseFollower | None = None,
        searcher: VisualSearcher | None = None,
        measurement: CenteredMeasurement | None = None,
        multiview: MultiViewHeightMeasurement | None = None,
        stations: StationProvider | None = None,
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel
        # config 缺省 None = 不下压（旧测试边界；生产恒接线）
        self._config = config
        self._follower = follower
        self._searcher = searcher
        self._measurement = measurement
        # 多目逐实例高度测量（issue #1332）：块测量/叠放承载面测量的唯一来源，
        # 生产恒接线（registry 工厂）；stations 提供候选观察位序列
        self._multiview = multiview
        self._stations = stations

    async def execute(self, task: AssemblyTask, *, motion) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。"""
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        # 叠放判定（issue #1332 决议 19）：显式 target_kind=block 指令走叠放
        # （承载面 = 该已放置块顶面，放置前当前重新多目观测）；槽目标维持
        # 占用跳过语义（同槽重复放置是误指令，不是叠放）
        if task.target_kind != "block" and self._workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_OCCUPIED)
        support_color = target_color if task.target_kind == "block" else None

        # 先托盘后物块（issue #188）：上一步复测后臂在 target 侧，原地拍托盘
        await self._goto_area_obs("target", motion)
        support_measurement: BlockMeasurement | None = None
        tray_selection: VisionSelectionResult | None = None
        tray: TrayObject | None = None
        tray_recovered = False
        if support_color is not None:
            # 叠放路径：承载块顶面重新多目观测（不沿用旧测量或原放置坐标）
            support_measurement = await self._measure_block(support_color, motion, area="target")
            self._cancel.checkpoint()
            if support_measurement is None:
                return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)
        else:
            tray_selection = await self._locate_tray(target_color, motion)
            self._cancel.checkpoint()
            tray = tray_selection.selected
            if tray is None:
                # 板/槽出视野恢复（issue #341，ADR 0014）：先搜索再谈失败；搜索后裁决
                # 由 resolve_recovery 完成（搜索本身就是触发），不再走三信号 resolve
                recovery = await self._recover_tray(target_color, motion)
                self._cancel.checkpoint()
                if recovery is not None:
                    if recovery.action is BoardFollowAction.ABORT:
                        return AssemblyStepResult(
                            task=task,
                            tray_selection=tray_selection,
                            failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                            abort_reason=recovery.reason,
                        )
                    tray = recovery.tray
                    tray_recovered = True
            if tray is None:
                return AssemblyStepResult(
                    task=task,
                    tray_selection=tray_selection,
                    failure=AssemblyStepFailure.TRAY_NOT_FOUND,
                )
            # 板位姿跟随（issue #273/#311，ADR 0011）：单口裁决——提交定位结果，
            # 消费「继续/中止 + 目标托盘」，不再驱动两阶段 interface
            follower = self._follower
            if follower is not None and not tray_recovered:
                outcome = await follower.resolve(target_color, tray, tray_selection)
                if outcome is not None:
                    if outcome.action is BoardFollowAction.ABORT:
                        return AssemblyStepResult(
                            task=task,
                            tray_selection=tray_selection,
                            failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                            abort_reason=outcome.reason,
                        )
                    tray = outcome.tray

        await self._goto_area_obs("source", motion)
        block_measurement = await self._measure_block(block_color, motion, area="source")
        self._cancel.checkpoint()
        if block_measurement is None:
            return AssemblyStepResult(
                task=task,
                tray_selection=tray_selection,
                failure=AssemblyStepFailure.HEIGHT_UNRESOLVED,
            )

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

        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._goto_area_obs("target", motion, reobserve=True)
            # 复检升级（issue #273）：验证块落预期槽位；旧「托盘消失即成功」在残留/
            # 遮挡场景静默误判成功（2026-08-07 实锤）
            expected_xy = (
                support_measurement.xy_m if support_measurement is not None else self._vision.base_position(tray)
            )
            with image_stage_scope(
                self._vision, TaskImageStage("placement_check", block_color=block_color, tray_color=target_color)
            ):
                measurement = self._measurement
                if measurement is not None:
                    placed_ok = await measurement.confirm_placed(
                        target_color,
                        waypoint=self._obs_station("target")[1],
                        block_color=block_color,
                        expected_xy=expected_xy,
                        exclude_near=list(self._workspace.placed_exclusions()),
                        motion=motion,
                    )
                else:
                    pose = await self._robot.get_pose()
                    placed_ok = await self._vision.confirm_placed(
                        target_color,
                        pose,
                        waypoint=self._obs_station("target")[1],
                        block_color=block_color,
                        expected_xy=expected_xy,
                        exclude_near=list(self._workspace.placed_exclusions()),
                    )
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED

        # 固连关系建立(issue #1333 grilling 4/7):单步落槽即写 block_on_slot;
        # 复检 FAILED 记 ANOMALOUS——仍占槽(目标位不再被后续步骤触碰),但不进排除集
        # (放置位置未知,写入即毒化「就近已放置排除」,issue #273 口径延续);
        # ANOMALOUS 播报语义随 W3b 复检重定义落地,本批保持既有行为等价
        slot_key = WorkspaceObject.tray(target_color).constellation_key
        self._workspace.record_block_on_slot(
            instance_id=block_measurement.instance_id,
            slot_id=slot_key,
            reason="placement_action",
        )
        if confirmation is PlacementConfirmation.FAILED:
            self._workspace.mark_relation_anomalous(
                instance_id=block_measurement.instance_id,
                reason="placement_check_failed",
            )
        return AssemblyStepResult(
            task=task,
            block_selection=block_measurement,
            tray_selection=tray_selection,
            confirmation=confirmation,
            failure=AssemblyStepFailure.PLACEMENT_FAILED if confirmation is PlacementConfirmation.FAILED else None,
        )

    async def _measure_block(self, color: str, motion, *, area: Literal["source", "target"]) -> BlockMeasurement | None:
        """多目逐实例高度测量（issue #1332）：候选观察位状态机返回 BlockMeasurement。

        质量闸未过/失败次数达上限 → None（调用方按 HEIGHT_UNRESOLVED 失败，
        不退回单目/样例/历史高度）。源区测量带已放置排除集（20mm 消歧同语义）。
        """
        multiview = self._multiview
        if multiview is None:
            raise RuntimeError("装配步未接线多目测量服务（MultiViewHeightMeasurement）")
        station_names = self._station_names(area)
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=color)):
            measurement = await multiview.measure_block(
                color,
                size_mm=top_size_mm_for(color),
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

    def _station_names(self, area: Literal["source", "target"]) -> list[str]:
        """本区候选观察位序列（主观察位 + 配置子观察点，issue #550 站位配置）。"""
        waypoint, _owner = self._obs_station(area)
        names = [waypoint]
        if self._stations is not None:
            names.extend(station.waypoint for station in self._stations.stations(area) if station.waypoint not in names)
        return names

    async def _locate_tray(self, color: str, motion) -> VisionSelectionResult:
        """目标区找槽：接线归中双拍时同款双拍（归中目标 = 建图先验/选中槽位）。"""
        with image_stage_scope(self._vision, TaskImageStage("tray_locate", color=color)):
            measurement = self._measurement
            if measurement is not None:
                return await measurement.find_tray(
                    color,
                    waypoint=self._obs_station("target")[1],
                    hint_xy=self._prior_hint(WorkspaceObject.tray(color)),
                    exclude_near=list(self._workspace.placed_exclusions()),
                    motion=motion,
                )
            pose = await self._robot.get_pose()
            return await self._vision.find_tray_detailed(
                color,
                pose,
                waypoint=self._obs_station("target")[1],
                hint_xy=self._prior_hint(WorkspaceObject.tray(color)),
                exclude_near=list(self._workspace.placed_exclusions()),
            )

    async def _recover_tray(self, target_color: str, motion):
        """槽侧搜索恢复（issue #341）：搜索 + resolve_recovery 裁决；未接线/未找到返 None。"""
        searcher = self._searcher
        follower = self._follower
        if searcher is None or follower is None:
            return None
        found = await searcher.reobserve_board(target_color, motion=motion, follower=follower)
        if found is None:
            return None
        return await follower.resolve_recovery(target_color, found.tray, found.observed)

    def _obs_station(self, area: Literal["source", "target"]) -> tuple[str, str]:
        """本区观察位（示教点位, 标定属主）：首选观察位（issue #341）优先，缺省回落主观察位。"""
        return self._workspace.preferred_station(area) or _DEFAULT_STATIONS[area]

    async def _goto_area_obs(self, area: Literal["source", "target"], motion, *, reobserve: bool = False) -> None:
        """移动到本区观察位（首选位优先）；非主观察位的 goto 走采样动作（为任意站位设计）。"""
        waypoint, _owner = self._obs_station(area)
        if waypoint == _DEFAULT_STATIONS[area][0]:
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

    def _prior_hint(self, obj: WorkspaceObject) -> tuple[float, float] | None:
        """槽侧建图先验作消歧 hint（清单形状，现行实现恰为 0 或 1 个）。"""
        priors = self._workspace.prior_positions(obj)
        return priors[0] if priors else None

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
