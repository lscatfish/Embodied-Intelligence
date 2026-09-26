# SPDX-License-Identifier: Apache-2.0
"""任务二显式动作序列（工包 E，issue #1814）。

tray / stack 两类显式动作列表与薄驱动：

- **tray 序列**（等高任务几何下的入槽步）：资源预检 → 槽定位/原板跟随 →
  源定位/归中 → 记 origin → pick → 原入槽 place → S+H 复检 → 提交槽关系；
- **stack 序列**（叠放步）：资源预检 → 抓取前承载定位/归中确认（承载位置/角度
  现拍）→ 源定位/归中 → 记 origin → pick → 持块返回目标区再测承载（现拍确认
  未被移动）→ 定向 place → 回目标区观察位 → S+2H 复检 → 提交叠放关系。

共享源定位 / 抓取 / 复检动作；动作间不靠隐式实例变量互相取数——业务数据全部
显式挂 ``AssemblyStepState`` 传递。异常（通信/运动/几何失效）不转 skip：
包装 ``AssemblySequenceError``（携带 state/phase 留痕）结构化上抛，恢复编排归
工包 F。源缺失复用 VisualSearcher 站点遍历（主位+子位），找到即用其位置作
hint 再以 TaskGeometry 表面口径重定位，不退回面积估高。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.context import TaskCancelledError
from embodied_agent.agent.tasks.assembly.models import (
    AssemblyPhase,
    AssemblyStepFailure,
    AssemblyStepResult,
    AssemblyStepState,
    PickOrigin,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.assembly.prior import DEFAULT_TRAY_MAPPING_STATION
from embodied_agent.agent.workspace import BoardAbortReason, BoardFollowAction, WorkspaceObject
from embodied_agent.robot.placement.math import CarriedOrientation
from embodied_agent.vision.surface_geometry import (
    ObservationSurface,
    SurfaceMeasurement,
    build_origin_reference,
    support_footprint,
)
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.flows.task2 import Task2Motion
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.models import TrayObject
    from embodied_agent.vision.service import VisionSelectionResult, VisionService
    from embodied_agent.vision.surface_geometry import SupportFootprint, TaskGeometry

# 观察位跳过阈值（米）：当前位姿与目标点位距离小于它则已在观察位，跳过 goto
# （与建图站位去重 _STATION_DEDUP_M 同口径）
OBS_SKIP_TOLERANCE_M = 0.02

# 各区缺省观察位（示教点位, 标定属主）；首选观察位（issue #341）未设置时的回落；
# 目标区与建图主站位同一定义（单一事实来源），源区主观察位无其他消费者就地定义
_DEFAULT_STATIONS: dict[str, tuple[str, str]] = {
    "source": (SOURCE_AREA_OBS, SOURCE_AREA_OBS),
    "target": (DEFAULT_TRAY_MAPPING_STATION.waypoint, DEFAULT_TRAY_MAPPING_STATION.calibration_owner),
}


class AssemblySequenceError(RuntimeError):
    """序列执行异常（工包 E）：state/phase 留痕后结构化上抛（恢复编排归工包 F）。"""

    def __init__(self, message: str, *, state: AssemblyStepState) -> None:
        super().__init__(message)
        self.state = state
        self.phase = state.phase


class AssemblySequence:
    """tray/stack 显式动作序列驱动（工包 E，issue #1814）。

    依赖经构造期显式注入（与 AssemblyStepExecutor 同一批窄依赖）；观察位
    选择/goto 辅助亦收敛在本对象（旧 VM 兼容路径委托同一实现，不复制）。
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

    # ─── 薄驱动 ───

    async def run(self, state: AssemblyStepState, *, motion: Task2Motion) -> AssemblyStepResult:
        """驱动本步动作序列：可预期失败写 state.outcome 正常返回；异常结构化上抛。

        取消不是异常路径（原样上抛）；序列内部已结构化的 AssemblySequenceError
        原样上浮（不二次包装——恢复编排按类型/消息分类，嵌套即加重负担）；
        通信/运动/几何失效不转 skip，包装为携带 phase 留痕的结构化异常
        （HaltRequired 类归工包 F，本包不建）。
        """
        try:
            if state.task.target_kind == "tray":
                outcome = await self.run_tray(state, motion=motion)
            else:
                outcome = await self.run_stack(state, motion=motion)
        except (TaskCancelledError, asyncio.CancelledError, AssemblySequenceError):
            raise
        except Exception as exc:  # noqa: BLE001 - 统一转为带 phase 留痕的结构化异常上抛
            raise AssemblySequenceError(
                f"第{state.task.seq}步序列异常（phase={state.phase.value}）: {exc}", state=state
            ) from exc
        state.outcome = outcome
        return outcome

    # ─── tray 序列：资源预检 → 槽定位/原板跟随 → 源定位/归中 → 记 origin → ───
    # ─── pick → 原入槽 place → S+H 复检 → 提交槽关系 ───

    async def run_tray(self, state: AssemblyStepState, *, motion: Task2Motion) -> AssemblyStepResult:
        task = state.task
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        geometry = self._require_geometry(state)

        # 动作 1：资源预检（源块本局唯一 + 目标槽未占用）
        if self._workspace.is_block_consumed(block_color):
            return self._failure(state, AssemblyStepFailure.BLOCK_CONSUMED)
        if self._workspace.is_tray_occupied(target_color):
            return self._failure(state, AssemblyStepFailure.TRAY_OCCUPIED)

        # 动作 2：槽定位/原板跟随（复用槽侧既有路径：消歧/搜索恢复/跟随裁决）
        await self.goto_area_obs("target", motion)
        tray = await self._locate_slot(state, target_color, motion, geometry)
        if isinstance(tray, AssemblyStepResult):
            return tray
        self._cancel.checkpoint()

        # 动作 3+4：源定位/归中（TaskGeometry 表面口径）并记 origin
        await self.goto_area_obs("source", motion)
        source = await self._locate_source(state, motion)
        if isinstance(source, AssemblyStepResult):
            return source
        self._cancel.checkpoint()

        # 动作 5：pick（记 carried 姿态）
        await self._pick_source(state, motion, source)
        self._cancel.checkpoint()

        # 动作 6：原入槽 place（attempted 预记——释放尝试即占用目标）
        place_target = self._vision.build_place_target(
            tray, press_m=self._config.place_press_m if self._config is not None else None
        )
        tray_base = self._vision.base_position(tray)
        self._workspace.record_placement(block_color, target_color, tray_base, confirmed=False)
        state.phase = AssemblyPhase.PLACE_IN_PROGRESS
        await motion.place_block(place_target, tray_key=WorkspaceObject.tray(target_color).constellation_key)
        state.phase = AssemblyPhase.RELEASED
        self._cancel.checkpoint()

        # 动作 7：S+H 复检（验证块落在槽内底层块顶表面，禁止「槽消失即成功」）
        # 角度门参照 = 当步槽建档角（issue #1892：放置 yaw 已改用槽实测角，复检同口径闭环）
        await self.goto_area_obs("target", motion, reobserve=True)
        recheck = await self._measure_placed(
            motion,
            color=block_color,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=tray_base,
            geometry=geometry,
            stage=TaskImageStage(
                "placement_check",
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            ),
            reference_angle_deg=tray.angle,
        )
        state.recheck_measurement = recheck  # 深查落点证据帧（工包 F）
        state.phase = AssemblyPhase.RECHECKED
        if recheck.failure is None or recheck.failure == "angle_out_of_tolerance":
            # 歪块记完成（ADR 0030-1）：位置在门内、仅角度超门——以实测位姿（含歪角）
            # 写入记完成，偏差留痕不播报不恢复；后续叠放承载按实测歪角处理
            if recheck.failure == "angle_out_of_tolerance":
                self._log(
                    "agent",
                    "skewed_block_accepted",
                    f"{block_color} 歪块记完成：实测角偏差 {recheck.angle_delta_deg:+.2f}°（位置在容差内）",
                )
            # 动作 8：提交槽关系（位置可信 + S+H 表面证据升级承载资格）
            measured_xy = _measurement_xy(recheck)
            self._workspace.record_placement(block_color, target_color, measured_xy, confirmed=True)
            self._workspace.confirm_support(block_color, measured_xy)
            return self._success(
                state, confirmation=PlacementConfirmation.CONFIRMED, recheck_image_paths=_evidence_frames(recheck)
            )
        # 位置超差/足迹越界（所见即块但没放好）与无落点证据（not_detected/layer_unresolved）
        # 同走 PLACEMENT_FAILED——前者落点证据在案不进携带检查，后者由 task 层深查
        # （ADR 0030-2）；均记 failed 继续整卡，不停机
        # attempted 占用保留、不写位置（写入即毒化排除集，issue #273）
        return self._failure(
            state,
            AssemblyStepFailure.PLACEMENT_FAILED,
            confirmation=PlacementConfirmation.FAILED,
            recheck_image_paths=_evidence_frames(recheck),
        )

    # ─── stack 序列：资源预检 → 抓取前承载定位/归中确认 → 源定位/归中 → ───
    # ─── 记 origin → pick → 持块返回目标区再测承载 → 定向 place → ───
    # ─── S+2H 复检 → 提交叠放关系 ───

    async def run_stack(self, state: AssemblyStepState, *, motion: Task2Motion) -> AssemblyStepResult:
        task = state.task
        block_color = to_zh(task.block_color)
        support_color = to_zh(task.target_color)
        geometry = self._require_geometry(state)

        # 动作 1：资源预检（源块唯一 + 承载已验证入槽 + 承载顶未被占用）
        if self._workspace.is_block_consumed(block_color):
            return self._failure(state, AssemblyStepFailure.BLOCK_CONSUMED)
        support_record = self._workspace.support_for_color(support_color)
        if support_record is None:
            # #1947 物理裁决：承载步复测误报失败 → 入槽记录在场但未验证，放行
            # 承载定位现拍（hint 择近）裁决物理在位；无任何记录才是真未放置
            support_record = self._workspace.placement_record_for_support(support_color)
            if support_record is None:
                return self._failure(state, AssemblyStepFailure.SUPPORT_UNCONFIRMED)
        state.support_record = support_record
        if self._workspace.is_support_occupied(support_color):
            return self._failure(state, AssemblyStepFailure.SUPPORT_OCCUPIED)

        # 动作 2：抓取前承载定位/归中确认（承载位置/角度现拍，非建图槽位）
        await self.goto_area_obs("target", motion)
        support = await self._locate_support(state, support_color, motion, geometry)
        if isinstance(support, AssemblyStepResult):
            return support
        support_xy = _measurement_xy(support)
        self._cancel.checkpoint()

        # 动作 3+4：源定位/归中并记 origin
        await self.goto_area_obs("source", motion)
        source = await self._locate_source(state, motion)
        if isinstance(source, AssemblyStepResult):
            return source
        self._cancel.checkpoint()

        # 动作 5：pick（记 carried 姿态）
        await self._pick_source(state, motion, source)
        self._cancel.checkpoint()

        # 动作 6：持块返回目标区再测承载（现拍确认未被移动，用最新观测做放置目标）
        await self.goto_area_obs("target", motion, reobserve=True)
        remeasure = await self._measure_placed(
            motion,
            color=support_color,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=support_xy,
            geometry=geometry,
            stage=TaskImageStage("support_recheck", color=support_color),
        )
        if remeasure.failure is not None and remeasure.failure != "angle_out_of_tolerance":
            # 持块中承载不可再确认（被移动/遮挡/位置超差）：上层仍被持有，继续后续步骤会在
            # 吸盘占用状态下抓取——结构化异常中止整卡，phase 停在 carried 交工包 F
            # （Task2Motion.return_to_source 为其归还积木）。
            # 歪承载（角度超门、位置在门内）不算失守（ADR 0030-1）——承载歪角随
            # support_footprint 的实测角进入叠放对齐，天然兼容
            raise AssemblySequenceError(
                f"持块后承载 {support_color} 不可再确认（{remeasure.failure}），第{task.seq}步中止，方块仍在吸盘上",
                state=state,
            )
        current_xy = _measurement_xy(remeasure)
        self._workspace.confirm_support(support_color, current_xy)
        footprint = support_footprint(remeasure, geometry=geometry)
        target = self._vision.build_stack_target(
            remeasure.selected,
            geometry=geometry,
            press_m=self._config.place_press_m if self._config is not None else None,
        )
        self._cancel.checkpoint()

        # 动作 7：定向 place（上层对齐承载当前观测角；attempted 预记占用承载顶）
        self._workspace.record_stack(block_color, support_color, current_xy, confirmed=False)
        state.phase = AssemblyPhase.PLACE_IN_PROGRESS
        await motion.place_on_block(target, state.carried_orientation)
        state.phase = AssemblyPhase.RELEASED
        self._cancel.checkpoint()

        # 动作 8：S+2H 复检（STACK_TOP 表面 + 中心/方向/足迹门，C 的 measure 单点）。
        # 先回目标区观察位再拍：放置收尾姿态相机贴近块顶（近距 FOV 收窄 + 相机与
        # 法兰有安装偏移），直接复检会把块拍出视野（issue #1819 实测 not_detected）
        # 或压在 FOV 边缘（中心偏差/层判别畸变）——与 run_tray 动作 7 同口径
        await self.goto_area_obs("target", motion, reobserve=True)
        recheck = await self._measure_placed(
            motion,
            color=block_color,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=current_xy,
            geometry=geometry,
            stage=TaskImageStage(
                "placement_check",
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=support_color,
            ),
            support=footprint,
        )
        state.recheck_measurement = recheck  # 深查落点证据帧（工包 F）
        state.phase = AssemblyPhase.RECHECKED
        if recheck.failure is None or recheck.failure == "angle_out_of_tolerance":
            # 歪块记完成（ADR 0030-1）：角度超门不中止——以实测位姿提交叠放关系
            if recheck.failure == "angle_out_of_tolerance":
                self._log(
                    "agent",
                    "skewed_block_accepted",
                    f"{block_color} 歪块记完成：实测角偏差 {recheck.angle_delta_deg:+.2f}°（位置在容差内）",
                )
            # 动作 9：提交叠放关系
            self._workspace.record_stack(block_color, support_color, _measurement_xy(recheck), confirmed=True)
            return self._success(
                state,
                confirmation=PlacementConfirmation.CONFIRMED,
                recheck_image_paths=_evidence_frames(remeasure, recheck),
            )
        # 已释放但视觉失败：不得再次触碰调整；attempted 占用与失败记录保留，
        # 记 failed 继续整卡不停机（ADR 0030-2）；无落点证据由 task 层深查携带
        return self._failure(
            state,
            AssemblyStepFailure.PLACEMENT_FAILED,
            confirmation=PlacementConfirmation.FAILED,
            recheck_image_paths=_evidence_frames(remeasure, recheck),
        )

    # ─── 共享动作 ───

    async def _locate_slot(
        self, state: AssemblyStepState, target_color: str, motion: Task2Motion, geometry: TaskGeometry
    ) -> TrayObject | AssemblyStepResult:
        """槽定位/原板跟随：消歧选择 → 缺失搜索恢复 → 板跟随单口裁决。"""
        with image_stage_scope(self._vision, TaskImageStage("tray_locate", color=target_color)):
            tray_selection = await self._require_measurement().find_tray(
                target_color,
                waypoint=self.obs_station("target")[1],
                hint_xy=self._prior_hint(WorkspaceObject.tray(target_color)),
                exclude_near=list(self._workspace.placed_exclusions()),
                motion=motion,
            )
        state.target_selection = tray_selection
        tray = tray_selection.selected
        tray_recovered = False
        if tray is None:
            recovery = await self.recover_tray(target_color, motion)
            self._cancel.checkpoint()
            if recovery is not None:
                if recovery.action is BoardFollowAction.ABORT:
                    return self._failure(state, AssemblyStepFailure.TRAY_POSE_UNCERTAIN, abort_reason=recovery.reason)
                tray = recovery.tray
                tray_recovered = True
        if tray is None:
            return self._failure(state, AssemblyStepFailure.TRAY_NOT_FOUND)
        follower = self._follower
        if follower is not None and not tray_recovered:
            outcome = await follower.resolve(target_color, tray, tray_selection, geometry=geometry)
            if outcome is not None:
                if outcome.action is BoardFollowAction.ABORT:
                    return self._failure(state, AssemblyStepFailure.TRAY_POSE_UNCERTAIN, abort_reason=outcome.reason)
                tray = outcome.tray
        return tray

    async def _locate_source(
        self, state: AssemblyStepState, motion: Task2Motion
    ) -> SurfaceMeasurement | AssemblyStepResult:
        """源定位/归中（SOURCE_BLOCK 表面口径）并记 origin（C 的原位基准契约）。"""
        found = await self._find_source_on_surface(state, motion)
        if found.selected is None:
            found = await self._search_source_on_surface(state, motion) or found
        state.source_selection = found
        if found.selected is None:
            return self._failure(state, AssemblyStepFailure.BLOCK_NOT_FOUND)
        source = _selection_to_surface_measurement(found, ObservationSurface.SOURCE_BLOCK)
        state.origin = PickOrigin(build_origin_reference(source, geometry=self._require_geometry(state)))
        return source

    async def _find_source_on_surface(self, state: AssemblyStepState, motion: Task2Motion) -> VisionSelectionResult:
        """源区表面定位（归中双拍；候选不唯一即失败，不随意第一项）。"""
        block_color = to_zh(state.task.block_color)
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=block_color)):
            return await self._require_measurement().find_on_surface(
                block_color,
                waypoint=self.obs_station("source")[1],
                geometry=state.geometry,
                surface=ObservationSurface.SOURCE_BLOCK,
                exclude_near=list(self._workspace.placed_exclusions()),
                motion=motion,
            )

    async def _search_source_on_surface(
        self, state: AssemblyStepState, motion: Task2Motion
    ) -> VisionSelectionResult | None:
        """源缺失恢复：复用 VisualSearcher 站点遍历（主位+子位），找到即用其位置作
        hint 再以 TaskGeometry 表面口径重定位（不退回面积估高）。"""
        block_color = to_zh(state.task.block_color)
        searcher = self._searcher
        if searcher is None:
            return None
        block = await searcher.find_missing_block(block_color, motion=motion)
        self._cancel.checkpoint()
        if block is None:
            return None
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=block_color)):
            return await self._require_measurement().find_on_surface(
                block_color,
                waypoint=self.obs_station("source")[1],
                geometry=state.geometry,
                surface=ObservationSurface.SOURCE_BLOCK,
                hint_xy=(block.x, block.y),
                exclude_near=list(self._workspace.placed_exclusions()),
                motion=motion,
            )

    async def _locate_support(
        self, state: AssemblyStepState, support_color: str, motion: Task2Motion, geometry: TaskGeometry
    ) -> SurfaceMeasurement | AssemblyStepResult:
        """抓取前承载定位/归中确认：SUPPORT_BLOCK 表面现拍（hint = 入槽记录位置——
        红块在黄槽承载即用黄槽内红块当前观测，不用红槽）。副位零检出回落主位。"""

        async def _find():
            with image_stage_scope(self._vision, TaskImageStage("support_locate", color=support_color)):
                # 不传 exclude_near：就近排除集是「已放置块位置」，承载定位要找的恰是
                # 已放置块本身——传入即自相排除（hint 指定入槽记录位置已足够消歧）
                return await self._require_measurement().find_on_surface(
                    support_color,
                    waypoint=self.obs_station("target")[1],
                    geometry=geometry,
                    surface=ObservationSurface.SUPPORT_BLOCK,
                    hint_xy=self._workspace.support_hint(support_color),
                    motion=motion,
                )

        found = await self._with_primary_fallback("target", motion, _find, f"承载定位({support_color})")
        if found.selected is None:
            return self._failure(state, AssemblyStepFailure.SUPPORT_NOT_FOUND)
        return _selection_to_surface_measurement(found, ObservationSurface.SUPPORT_BLOCK)

    async def _pick_source(self, state: AssemblyStepState, motion: Task2Motion, source: SurfaceMeasurement) -> None:
        """抓取源块：进入 pick 前先标 pick_in_progress；完成且 GETPOSE 成功才记 carried。"""
        block = source.selected
        origin = state.origin
        source_angle = origin.angle_deg if origin is not None else block.angle
        state.phase = AssemblyPhase.PICK_IN_PROGRESS
        pick_target = self._vision.build_pick_target(
            block, press_m=self._config.grip_press_m if self._config is not None else None
        )
        await motion.pick_block(pick_target)
        self._cancel.checkpoint()
        grasp_pose = await self._robot.get_pose()
        state.carried_orientation = CarriedOrientation(source_angle_deg=source_angle, grasp_pose=grasp_pose)
        state.phase = AssemblyPhase.CARRIED

    async def _measure_placed(
        self,
        motion: Task2Motion,
        *,
        color: str,
        surface: ObservationSurface,
        expected_xy: tuple[float, float],
        geometry: TaskGeometry,
        stage: TaskImageStage,
        support: SupportFootprint | None = None,
        reference_angle_deg: float | None = None,
    ) -> SurfaceMeasurement:
        """放置后表面复检（S+H / S+2H，C 的 measure 单点；复检门内建于服务）。

        入槽复检传 reference_angle_deg=当步槽建档角（issue #1892 角度门）；
        承载复测/叠放复检不传（叠放角度门走 support 通道）。副位零检出回落主位。
        """

        async def _measure():
            with image_stage_scope(self._vision, stage):
                return await self._require_measurement().measure_on_surface(
                    color,
                    waypoint=self.obs_station("target")[1],
                    geometry=geometry,
                    surface=surface,
                    expected_xy=expected_xy,
                    support=support,
                    reference_angle_deg=reference_angle_deg,
                    motion=motion,
                )

        return await self._with_primary_fallback("target", motion, _measure, f"复检({color})")

    async def recover_tray(self, target_color: str, motion: Task2Motion):
        """槽侧搜索恢复（issue #341）：搜索 + resolve_recovery 裁决；未接线/未找到返 None。"""
        searcher = self._searcher
        follower = self._follower
        if searcher is None or follower is None:
            return None
        found = await searcher.reobserve_board(target_color, motion=motion, follower=follower)
        if found is None:
            return None
        return await follower.resolve_recovery(target_color, found.tray, found.observed)

    # ─── 结果构造 ───

    def _failure(
        self,
        state: AssemblyStepState,
        failure: AssemblyStepFailure,
        *,
        confirmation: PlacementConfirmation | None = None,
        abort_reason: BoardAbortReason | None = None,
        recheck_image_paths: tuple[str, ...] = (),
    ) -> AssemblyStepResult:
        return AssemblyStepResult(
            task=state.task,
            block_selection=state.source_selection,
            tray_selection=state.target_selection,
            confirmation=confirmation,
            failure=failure,
            abort_reason=abort_reason,
            recheck_image_paths=recheck_image_paths,
        )

    def _success(
        self,
        state: AssemblyStepState,
        *,
        confirmation: PlacementConfirmation,
        recheck_image_paths: tuple[str, ...] = (),
    ) -> AssemblyStepResult:
        return AssemblyStepResult(
            task=state.task,
            block_selection=state.source_selection,
            tray_selection=state.target_selection,
            confirmation=confirmation,
            recheck_image_paths=recheck_image_paths,
        )

    # ─── 观察位辅助（旧 VM 兼容路径委托同一实现；公共函数见模块级） ───

    def obs_station(self, area: Literal["source", "target"]) -> tuple[str, str]:
        """本区观察位（示教点位, 标定属主）：首选观察位（issue #341）优先，缺省回落主观察位。"""
        return resolve_obs_station(self._workspace, area)

    async def goto_area_obs(
        self, area: Literal["source", "target"], motion: Task2Motion, *, reobserve: bool = False
    ) -> None:
        """移动到本区观察位（首选位优先）；非主观察位的 goto 走采样动作（为任意站位设计）。"""
        waypoint, _owner = self.obs_station(area)
        move = obs_move_for(waypoint, area, motion, reobserve=reobserve)
        await goto_observation(self._robot, self._log, waypoint, move)

    async def _with_primary_fallback(
        self, area: Literal["source", "target"], motion: Task2Motion, measure, describe: str
    ):
        """首选观察位测量零选中时回主观察位重跑一次（副位成像错配自愈，#1947）。

        大扭转后首选观察位多为恢复搜索记下的副位，其成像光照与主位颜色档案
        错配可成片零检出（2026-09-26 实机：红块放置完美，副位复测帧红块零
        检出被误报失败，主位帧同档案检出正常）。仅对零选中回落——有选中结果
        （含语义性 not_detected）一律原样返回，不做二次兜底；已在主观察位
        无从回落亦原样返回。
        """
        result = await measure()
        selected = getattr(result, "selected", None)
        if selected is not None or self.obs_station(area)[0] == _DEFAULT_STATIONS[area][0]:
            return result
        self._log("agent", "obs_primary_fallback", f"{describe}在首选观察位零检出，回主观察位重测")
        waypoint = _DEFAULT_STATIONS[area][0]
        await self._goto_obs(waypoint, obs_move_for(waypoint, area, motion, reobserve=True))
        return await measure()

    def prior_hint_for_tray(self, color: str) -> tuple[float, float] | None:
        """槽色（中文）的建图先验作消歧 hint（旧 VM 路径委托同一实现）。"""
        return self._prior_hint(WorkspaceObject.tray(color))

    def _prior_hint(self, obj: WorkspaceObject) -> tuple[float, float] | None:
        """槽侧建图先验作消歧 hint（清单形状，现行实现恰为 0 或 1 个）。"""
        priors = self._workspace.prior_positions(obj)
        return priors[0] if priors else None

    async def _goto_obs(self, waypoint: str, move) -> None:
        """移动到观察位（跳过判定单点在模块级 goto_observation，issue #188）。"""
        await goto_observation(self._robot, self._log, waypoint, move)

    # ─── 内部 ───

    def _require_geometry(self, state: AssemblyStepState) -> TaskGeometry:
        if state.geometry is None:
            raise AssemblySequenceError("等高序列需要任务几何（调用方冻结后传入）", state=state)
        return state.geometry

    def _require_measurement(self) -> CenteredMeasurement:
        if self._measurement is None:
            raise RuntimeError("等高序列需要归中测量接线（CenteredMeasurement）")
        return self._measurement


def resolve_obs_station(workspace: "AssemblyWorkspace | None", area: Literal["source", "target"]) -> tuple[str, str]:
    """本区观察位（示教点位, 标定属主）：首选观察位（issue #341）优先，缺省回落主观察位。

    序列与恢复协调（工包 F，issue #1815）共用的单一事实源；``workspace`` 为 None
    = 无首选位（直接回落缺省主观察位，测试边界）。
    """
    preferred = workspace.preferred_station(area) if workspace is not None else None
    return preferred or _DEFAULT_STATIONS[area]


def obs_move_for(
    waypoint: str, area: Literal["source", "target"], motion: "Task2Motion", *, reobserve: bool = False
) -> "Callable[[], Awaitable[bool]]":
    """观察位 → 移动动作：缺省主观察位走所在区语义动作，其余任意站位（首选位/子点）
    走采样动作（为任意站位设计）。序列与恢复共用（工包 F 单一事实源）。"""
    if waypoint == _DEFAULT_STATIONS[area][0]:
        if area == "source":
            return motion.move_to_source_observation
        return motion.reobserve_target if reobserve else motion.move_to_target_observation
    if area == "source":
        return lambda: motion.sample_source_prior(waypoint)
    return lambda: motion.sample_target_prior(waypoint)


async def goto_observation(
    robot: "RobotService",
    log: "Callable[[str, str, str], None]",
    waypoint: str,
    move: "Callable[[], Awaitable[bool]]",
) -> bool:
    """移动到观察位；当前已在该点位（位置容差内）则跳过运动（issue #188）。

    序列与恢复（工包 F）共用的跳过判定单点，不各自复制容差语义；返回移动
    动作结果（已在位跳过返回 True，恢复链据此判「未完成」硬故障）。
    """
    target = robot.waypoint_pose(waypoint)
    if target is not None:
        pose = await robot.get_pose()
        if math.dist((pose.x, pose.y, pose.z), (target.x, target.y, target.z)) < OBS_SKIP_TOLERANCE_M:
            log("robot", "obs_skip", f"已在观察位 {waypoint}，跳过 goto")
            return True
    return bool(await move())


def _selection_to_surface_measurement(result: VisionSelectionResult, surface: ObservationSurface) -> SurfaceMeasurement:
    """表面定位选择结果 → 结构化测量（字段零拷贝映射，校验仍走 C 的工厂）。

    SurfaceMeasurement 的 assessment/distance 复检语义字段在此为 None——本函数
    只做数据搬运（定位帧 → origin 基准 / 承载现拍坐标），层判别与容差门在
    measure 入口。
    """
    selected = result.selected
    candidate = next((entry for entry in result.candidates if entry.selected), None)
    if selected is None or candidate is None or candidate.pixel is None:
        raise ValueError("表面定位无选中候选像素证据，无法构造原位基准")
    return SurfaceMeasurement(
        surface=surface,
        selected=selected,
        pixel=candidate.pixel,
        image_path=result.image_path,
        distance_m=None,
        assessment=None,
        failure=None,
    )


def _measurement_xy(measurement: SurfaceMeasurement) -> tuple[float, float]:
    return (measurement.selected.x, measurement.selected.y)


def _evidence_frames(*measurements: SurfaceMeasurement) -> tuple[str, ...]:
    """复检/承载再测测量 → 证据帧路径（保序去空，SP-3：落盘帧关联到本步结果）。"""
    return tuple(dict.fromkeys(path for measurement in measurements if (path := measurement.image_path)))


__all__ = [
    "AssemblySequence",
    "AssemblySequenceError",
    "OBS_SKIP_TOLERANCE_M",
    "goto_observation",
    "obs_move_for",
    "resolve_obs_station",
]
