# SPDX-License-Identifier: Apache-2.0
"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次“定位托盘 → 定位方块 →
抓取放置 → 确认并更新世界状态”，调用方只负责会话、播报和失败策略。

工包 E（issue #1814）起本模块是调度入口：等高任务几何可用（OpenCV 后端 +
平面存档齐备 + 归中测量接线）时构造 ``AssemblyStepState`` 交
``AssemblySequence`` 驱动显式动作序列（tray / stack 两类，含定向叠放）；
不可用时走 VM 六色 N+0 兼容路径（``_execute_tray_legacy``，行为与既往一致），
block 目标显式失败（surface_backend_unavailable）。

拍摄路径换序（issue #188）：复测后臂停在 target 侧，旧序“先物块后托盘”让下一步
长途回 source 拍照、再去 target 拍照、再回 source 抓——每步多一次 target↔source 往返。
新序“先托盘后物块”：原地拍托盘（已在观察位则跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly.models import (
    AssemblyPhase,
    AssemblyStepFailure,
    AssemblyStepResult,
    AssemblyStepState,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.assembly.sequence import (
    OBS_SKIP_TOLERANCE_M,
    AssemblySequence,
)
from embodied_agent.agent.workspace import BoardFollowAction, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.robot.placement.math import CarriedOrientation
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.flows.task2 import Task2Motion
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.service import VisionSelectionResult, VisionService
    from embodied_agent.vision.surface_geometry import TaskGeometry

# 结果三类型自 models 迁入（工包 E），re-export 保持既有 import 路径不变
__all__ = [
    "AssemblyStepExecutor",
    "AssemblyStepFailure",
    "AssemblyStepResult",
    "OBS_SKIP_TOLERANCE_M",
    "PlacementConfirmation",
]


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace/log/cancel 五个
    窄依赖；follower/searcher 为显式可选接线（None = 旧行为边界，检查原地守卫
    显式参数）。measurement（issue #673 归中双拍）同为可选接线：等高序列的
    必需依赖（None = 只走 VM 兼容路径）。

    工包 E（issue #1814）：等高任务几何可用时 execute 构造 ``AssemblyStepState``
    驱动 ``AssemblySequence``（tray / stack 显式动作序列）；序列异常包装
    ``AssemblySequenceError``（state/phase 留痕）上抛，恢复编排归工包 F。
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
        # 序列驱动器共享同一批依赖；观察位/goto/恢复辅助也由它单点提供（旧路径委托）
        self._sequence = AssemblySequence(
            robot,
            vision,
            workspace,
            log,
            cancel,
            config=config,
            follower=follower,
            searcher=searcher,
            measurement=measurement,
        )

    async def execute(
        self,
        task: AssemblyTask,
        *,
        motion: Task2Motion,
        geometry: TaskGeometry | None = None,
        state: AssemblyStepState | None = None,
    ) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。

        ``geometry`` 为本局冻结的任务几何（task 层冻结一次传入）；缺省时本方法
        现冻结（测试直调便利路径）。等高不可用：tray 目标走 VM 兼容路径，
        block 目标显式失败。``state`` 缺省内部构造；task 层传入自有实例后，
        取消（TaskCancelledError/CancelledError）发生在序列任意阶段时 phase
        留痕在调用方实例上（总评审 F1：在途 stop 的 requires_reset 派生源）。
        """
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        if state is None:
            state = AssemblyStepState(task=task)
        if self._surface_sequence_ready():
            state.geometry = geometry if geometry is not None else self._vision.geometry_snapshot()
            result = await self._sequence.run(state, motion=motion)
            result.state = state  # 执行状态回填（工包 F：深查取 phase/origin/recheck）
            return result
        if task.target_kind == "block":
            # 等高任务几何不可用（VM 后端/未标定）：叠放目标不可执行，
            # 不发起任何运动、不冒充成功（替代 issue #1809 的接线前短路标记）
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.SURFACE_BACKEND_UNAVAILABLE)
        result = await self._execute_tray_legacy(state, motion=motion)
        result.state = state  # 执行状态回填（工包 F，与等高路径同口径）
        return result

    # ─── VM 六色 N+0 兼容路径（等高不可用；行为与既往一致） ───

    async def _execute_tray_legacy(self, state: AssemblyStepState, *, motion: Task2Motion) -> AssemblyStepResult:
        """旧入槽路径：先托盘后物块 → 抓放 → 复检 → 记录（issue #188 换序保持）。"""
        task = state.task
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)

        if self._workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_OCCUPIED)

        # 先托盘后物块（issue #188）：上一步复测后臂在 target 侧，原地拍托盘
        await self._sequence.goto_area_obs("target", motion)
        tray_selection = await self._locate_tray(target_color, motion)
        self._cancel.checkpoint()
        tray = tray_selection.selected
        tray_recovered = False
        if tray is None:
            # 板/槽出视野恢复（issue #341，ADR 0014）：先搜索再谈失败；搜索后裁决
            # 由 resolve_recovery 完成（搜索本身就是触发），不再走三信号 resolve
            recovery = await self._sequence.recover_tray(target_color, motion)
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

        await self._sequence.goto_area_obs("source", motion)
        block_selection = await self._locate_block(block_color, motion)
        self._cancel.checkpoint()
        state.target_selection = tray_selection
        state.source_selection = block_selection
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

        # 抓放高度组装单点收口（issue #637，原内联公式已下沉 VisionService 公共
        # 方法）：抓取 z = 台面触摸 + 块高 − 下压（全触摸链，issue #660/#661：面积
        # 估高不再进指令 z），下压量由弹簧吸收（config 缺省 None = 不下压）；
        # 放置 z = 槽底 + 块高；VM 后端/未标定无存档时沿用检测 z 不动
        state.phase = AssemblyPhase.PICK_IN_PROGRESS
        pick_target = self._vision.build_pick_target(
            block, press_m=self._config.grip_press_m if self._config is not None else None
        )
        await motion.pick_block(pick_target)
        self._cancel.checkpoint()
        grasp_pose = await self._robot.get_pose()
        state.carried_orientation = CarriedOrientation(source_angle_deg=block.angle, grasp_pose=grasp_pose)
        state.phase = AssemblyPhase.CARRIED
        place_target = self._vision.build_place_target(
            tray, press_m=self._config.place_press_m if self._config is not None else None
        )
        # attempted 预记（工包 E）：释放尝试即占用目标，复检结果再定最终记录
        self._workspace.record_placement(block_color, target_color, self._vision.base_position(tray), confirmed=False)
        state.phase = AssemblyPhase.PLACE_IN_PROGRESS
        # tray_key 路由自动补偿层 B（issue #265）；缺省行为与无补偿时完全一致
        await motion.place_block(place_target, tray_key=WorkspaceObject.tray(target_color).constellation_key)
        state.phase = AssemblyPhase.RELEASED
        self._cancel.checkpoint()

        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._sequence.goto_area_obs("target", motion, reobserve=True)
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
                        waypoint=self._sequence.obs_station("target")[1],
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
                        waypoint=self._sequence.obs_station("target")[1],
                        block_color=block_color,
                        expected_xy=self._vision.base_position(tray),
                        exclude_near=list(self._workspace.placed_exclusions()),
                    )
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED
        state.phase = AssemblyPhase.RECHECKED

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

    async def _locate_block(self, color: str, motion: Task2Motion) -> VisionSelectionResult:
        """源区找块：接线归中双拍时粗拍定位 → 归中 → 精拍取 xy/angle（issue #673）。"""
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=color)):
            measurement = self._measurement
            if measurement is not None:
                return await measurement.find_block(
                    color,
                    waypoint=self._sequence.obs_station("source")[1],
                    # 块侧无模型（ADR 0014）：无 hint 可传，每次现拍现找
                    exclude_near=list(self._workspace.placed_exclusions()),
                    motion=motion,
                )
            pose = await self._robot.get_pose()
            return await self._vision.find_block_detailed(
                color,
                pose,
                waypoint=self._sequence.obs_station("source")[1],
                exclude_near=list(self._workspace.placed_exclusions()),
            )

    async def _locate_tray(self, color: str, motion: Task2Motion) -> VisionSelectionResult:
        """目标区找槽：接线归中双拍时同款双拍（归中目标 = 建图先验/选中槽位）。"""
        with image_stage_scope(self._vision, TaskImageStage("tray_locate", color=color)):
            measurement = self._measurement
            if measurement is not None:
                return await measurement.find_tray(
                    color,
                    waypoint=self._sequence.obs_station("target")[1],
                    hint_xy=self._sequence.prior_hint_for_tray(color),
                    exclude_near=list(self._workspace.placed_exclusions()),
                    motion=motion,
                )
            pose = await self._robot.get_pose()
            return await self._vision.find_tray_detailed(
                color,
                pose,
                waypoint=self._sequence.obs_station("target")[1],
                hint_xy=self._sequence.prior_hint_for_tray(color),
                exclude_near=list(self._workspace.placed_exclusions()),
            )

    def _surface_sequence_ready(self) -> bool:
        """等高显式序列可用：OpenCV 后端 + 平面存档齐备 + 归中测量接线。"""
        return self._measurement is not None and bool(self._vision.surface_tasks_available())
