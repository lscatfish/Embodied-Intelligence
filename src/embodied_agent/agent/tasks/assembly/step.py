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
from embodied_agent.vision.service import VisionSelectionResult
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.robot.service import RobotService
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
    # 叠放目标未接线（issue #1809）：动作票 E 接线前 block 目标显式不支持，
    # 不发起任何运动、不冒充成功；值即 E 检索/替换的契约标记
    BLOCK_TARGET_UNSUPPORTED = "unsupported_until_stack_workpackage"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果（失败判定 = failure is not None）。"""

    task: AssemblyTask
    block_selection: VisionSelectionResult | None = None
    tray_selection: VisionSelectionResult | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：BoardAbortReason 枚举成员（issue #390 枚举化）
    abort_reason: BoardAbortReason | None = None
    # 本步是否经历视觉搜索恢复（issue #1809 报告逐步状态用；tray 侧 reobserve / block 侧 find_missing_block）
    recovered: bool = False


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
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel
        # config 缺省 None = 不下压（VM 后端 z=work_z 语义不动；旧测试边界）
        self._config = config
        self._follower = follower
        self._searcher = searcher
        self._measurement = measurement

    async def execute(self, task: AssemblyTask, *, motion) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。"""
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        # 叠放目标未接线短路（issue #1809）：动作票 E 接线前 block 目标显式失败，
        # 不发起任何运动、不触碰工作区、不冒充成功
        if task.target_kind == "block":
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.BLOCK_TARGET_UNSUPPORTED)

        if self._workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_OCCUPIED)

        # 先托盘后物块（issue #188）：上一步复测后臂在 target 侧，原地拍托盘
        await self._goto_area_obs("target", motion)
        tray_selection = await self._locate_tray(target_color, motion)
        self._cancel.checkpoint()
        tray = tray_selection.selected
        tray_recovered = False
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
                        # 恢复流程（reobserve 搜索）已发生，痕迹保留（评审修复 S-04）
                        recovered=True,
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
        block_selection = await self._locate_block(block_color, motion)
        self._cancel.checkpoint()
        block = block_selection.selected
        block_recovered = False
        if block is None and self._searcher is not None:
            # 块出视野恢复（issue #341，ADR 0014）：遍历源区站位再找，找到即用
            block = await self._searcher.find_missing_block(block_color, motion=motion)
            self._cancel.checkpoint()
            block_recovered = block is not None
        if block is None:
            return AssemblyStepResult(
                task=task,
                block_selection=block_selection,
                tray_selection=tray_selection,
                failure=AssemblyStepFailure.BLOCK_NOT_FOUND,
                # 槽侧已恢复的痕迹不因块缺失丢失（评审修复 S-04）
                recovered=tray_recovered or block_recovered,
            )

        # 抓放高度组装单点收口（issue #637，原 185-195 行内联公式已下沉
        # VisionService 公共方法）：抓取 z = 台面触摸 + 块高 − 下压（全触摸链，
        # issue #660/#661：面积估高不再进指令 z——渗色/光照漂移曾使块高系统性
        # 低估、指令 z 随 anchor 手感漂移），下压量由弹簧吸收（安全余量，量进
        # 配置；config 缺省 None = 不下压）；放置 z = 槽底 + 块高；VM 后端/
        # 未标定无存档时沿用检测 z 不动
        pick_target = self._vision.build_pick_target(
            block, press_m=self._config.grip_press_m if self._config is not None else None
        )
        await motion.pick_block(pick_target)
        self._cancel.checkpoint()
        place_target = self._vision.build_place_target(tray)
        # tray_key 路由自动补偿层 B（issue #265）；缺省行为与无补偿时完全一致
        await motion.place_block(place_target, tray_key=WorkspaceObject.tray(target_color).constellation_key)
        self._cancel.checkpoint()

        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._goto_area_obs("target", motion, reobserve=True)
            # 复检升级（issue #273）：验证块落预期槽位；旧「托盘消失即成功」在残留/
            # 遮挡场景静默误判成功（2026-08-07 实锤）
            with image_stage_scope(
                self._vision,
                TaskImageStage(
                    "placement_check",
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                ),
            ):
                measurement = self._measurement
                if measurement is not None:
                    placed_ok = await measurement.confirm_placed(
                        target_color,
                        waypoint=self._obs_station("target")[1],
                        block_color=block_color,
                        expected_xy=self._vision.base_position(tray),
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
                        expected_xy=self._vision.base_position(tray),
                        exclude_near=list(self._workspace.placed_exclusions()),
                    )
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED

        # 复检 FAILED：只记占用保护（不重复触碰目标位），不记位置——放置位置未知，
        # 写入排除集即毒化「就近已放置排除」（issue #273 修复失败也毒化）
        self._workspace.record_placement(
            block_color,
            target_color,
            self._vision.base_position(tray),
            confirmed=confirmation is not PlacementConfirmation.FAILED,
        )
        return AssemblyStepResult(
            task=task,
            block_selection=block_selection,
            tray_selection=tray_selection,
            confirmation=confirmation,
            failure=AssemblyStepFailure.PLACEMENT_FAILED if confirmation is PlacementConfirmation.FAILED else None,
            recovered=tray_recovered or block_recovered,
        )

    async def _locate_block(self, color: str, motion) -> VisionSelectionResult:
        """源区找块：接线归中双拍时粗拍定位 → 归中 → 精拍取 xy/angle（issue #673）。"""
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=color)):
            measurement = self._measurement
            if measurement is not None:
                return await measurement.find_block(
                    color,
                    waypoint=self._obs_station("source")[1],
                    # 块侧无模型（ADR 0014）：无 hint 可传，每次现拍现找
                    exclude_near=list(self._workspace.placed_exclusions()),
                    motion=motion,
                )
            pose = await self._robot.get_pose()
            return await self._vision.find_block_detailed(
                color,
                pose,
                waypoint=self._obs_station("source")[1],
                exclude_near=list(self._workspace.placed_exclusions()),
            )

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
