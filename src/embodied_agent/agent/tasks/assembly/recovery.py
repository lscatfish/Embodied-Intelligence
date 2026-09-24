# SPDX-License-Identifier: Apache-2.0
"""持块异常原位归还与恢复失败停留的协调服务（工包 F，issue #1815）。

``AssemblyRecovery`` 是任务二唯一的恢复协调服务：窄依赖 robot/vision/
measurement/cancel（+站位提供接缝 ``stations``），不复制几何/运动数学——
原位/携带判定算法在 C 的 ``inspect_source_origin``/``inspect_carried_block``，
归还运动在 E 的 ``Task2Motion.return_to_source``，归还复检走 C 的表面测量
（接线归中时用 ``CenteredMeasurement.measure_on_surface`` 同形入口）。

确定流程（issue #1815 定稿 + #1813 勘误 F 章节，本模块照此实现不重新裁决）：

1. **硬故障**：RobotCommandError、连接故障、运动取消/未完成、GETPOSE 失败、
   几何指纹变化（GeometryChangedError）——不尝试移动放回，halted 停止；
2. **可恢复感知故障**（已完成 pick 及 GETPOSE、通信正常）才进入原位检查；
   动作经 Task2Motion；过程中任何异常回步骤 1，不二次恢复自身；
3. 本步冻结的源观察站位（首选观察位与序列同源，issue #341）真实 GETPOSE +
   原位基准（C 的 inspect_source_origin）：
   ``original_present`` → not_picked（不释放、不再抓、不执行失败指令，
   继续独立步骤）；
4. **原位 empty 才允许归还**，且需携带证据（inspect_carried_block 两帧基线）
   确认块随工具；视觉不知道时返 unknown 不猜；
5. 原位 blocked/unknown：可试本区已配置子观察点复核（当前视角可能无法同时
   看到原位与携带块），全部耗尽即 halted 保留吸盘，不猜安全释放点，不要求
   现场人工移动；
6. 归还目标 = 源顶 T+H（**不减抓取 press_m**）、角取原始源角、xy 用 origin
   记录的原始地点（不跟随别的移动块）；
7. 归还抬升后按 SOURCE_BLOCK 表面复检，成功才 returned；失败 halted，不触碰
   修正已放块——返回的物块不当原目标任务完成（占用状态由上层保留）；
8. **release 后复检失败深查**：携带证据区分「仍在工具上」（走原位检查归还）、
   「已脱离且落点有证据」（released_at_target，保守占用继续独立步骤）、
   「无法确认」（halted）；不以空托盘或原位 empty 单独证明 carry。

用户 stop 优先打断恢复（checkpoint 原样上抛，不再派运动）；程序取消不等价
机械急停——在途运动异常不派恢复运动，保留错误交现场实机急停/确认。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.context import TaskCancelledError
from embodied_agent.agent.tasks.assembly.models import (
    AssemblyPhase,
    RecoveryDisposition,
    RecoveryOutcome,
)
from embodied_agent.agent.tasks.assembly.sequence import (
    goto_observation,
    obs_move_for,
    resolve_obs_station,
)
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.placement.math import PickTarget
from embodied_agent.vision.surface_geometry import (
    CarriedObservationFrame,
    GeometryChangedError,
    ObservationSurface,
)
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.assembly.models import AssemblyStepState, PickOrigin
    from embodied_agent.agent.tasks.assembly.prior import MappingStation
    from embodied_agent.agent.tasks.observation_stations import StationProvider
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.motion.flows.task2 import Task2Motion
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.opencv.origin_inspection import CarriedInspection, OriginInspection
    from embodied_agent.vision.service import VisionService
    from embodied_agent.vision.surface_geometry import OriginReference, SurfaceMeasurement, TaskGeometry
    from robot_protocol.pose import RobotPose

# 复检帧里「检出但位置/足迹不合格」的失败类别 = 落点有证据
# （not_detected = 无落点证据，块去向不明；ADR 0030 位置/角度门分立后,
# angle_out_of_tolerance 歪块在序列层记完成、不再到达本协调服务；层判别
# 自 2026-09-24 起只作诊断证据、不再产生失败类别）。
# task 层同用此集判定「落点证据在案、跳过深查直记 released_at_target」
LANDING_EVIDENCE_FAILURES = frozenset({"position_out_of_tolerance", "out_of_footprint"})

# 硬故障异常类型（工包 F 流程第 1 条）：运动/通信/几何失效——不尝试移动放回
HARD_FAULT_EXCEPTIONS = (RobotCommandError, ConnectionError, GeometryChangedError)


def is_hard_fault(exc: BaseException) -> bool:
    """沿异常链识别硬故障（运动/通信/几何，工包 F issue #1815 流程第 1 条）。

    序列异常以 ``AssemblySequenceError`` 包装上抛（``from exc`` 保因），恢复
    分派前用它判定：硬故障不进入原位检查/归还（在途运动位置未知，不存在
    可证明安全的自动放回）。链深 3 层覆盖序列驱动的单层包装与直传两种形态。
    """
    node: BaseException | None = exc.__cause__
    for _ in range(3):
        if node is None:
            return False
        if isinstance(node, HARD_FAULT_EXCEPTIONS):
            return True
        node = node.__cause__
    return False


class AssemblyRecovery:
    """恢复协调服务（工包 F，issue #1815）：编排 C 的判定算法与 E 的归还运动。

    构造窄依赖与 ``AssemblyStepExecutor`` 同款（``workspace`` 用于与序列同源的
    首选观察位解析，issue #341）；``stations`` 提供源/目标区观察站位序（主位 +
    子点，恢复检查的子点遍历用），``measurement`` 为归中复检同形入口（None =
    单拍 ``measure_block_on_surface`` 直连）。可选接线缺省 None 时子点不可用
    （携带双帧不可得即 halted，不猜）、观察位回落缺省主观察位（测试边界）。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        workspace: AssemblyWorkspace | None = None,
        measurement: CenteredMeasurement | None = None,
        stations: StationProvider | None = None,
    ):
        self._robot = robot
        self._vision = vision
        self._log = log
        self._cancel = cancel
        self._workspace = workspace
        self._measurement = measurement
        self._stations = stations

    async def recover(self, state: AssemblyStepState, *, motion: Task2Motion) -> RecoveryOutcome:
        """按 StepState 物理阶段分派恢复流程，返回处置结论（不抛业务异常）。

        取消不是异常路径（用户 stop 优先打断：原样上抛，不再派运动）；恢复
        过程中任何异常收敛为 halted（含 reason 留痕），不二次恢复自身。
        """
        self._cancel.checkpoint()
        try:
            if self._released_for_deep_check(state):
                outcome = await self._verify_released(state, motion=motion)
            else:
                outcome = await self._return_carried(state, motion=motion)
        except (TaskCancelledError, asyncio.CancelledError):
            raise
        except GeometryChangedError as exc:
            outcome = self._halted(f"任务几何已换版，停止恢复: {exc}")
        except (RobotCommandError, ConnectionError) as exc:
            outcome = self._halted(f"机械臂命令/连接故障，停止恢复: {exc}")
        except Exception as exc:  # noqa: BLE001 - 恢复路径异常统一收敛 halted，不二次恢复自身
            outcome = self._halted(f"恢复过程异常，停止: {exc}")
        self._log("agent", "recovery_outcome", f"第{state.task.seq}步处置={outcome.kind.value}: {outcome.reason}")
        return outcome

    # ─── 流程 A：release 后复检失败深查 ───

    @staticmethod
    def _released_for_deep_check(state: AssemblyStepState) -> bool:
        """已进入释放后阶段（release 指令已发出）：深查携带/落点。"""
        return state.phase in (AssemblyPhase.RELEASED, AssemblyPhase.RECHECKED)

    async def _verify_released(self, state: AssemblyStepState, *, motion: Task2Motion) -> RecoveryOutcome:
        """深查（勘误第 8 条）：先区分物块仍在工具上、已脱离且落点有证据、无法确认。"""
        recheck = state.recheck_measurement
        if not self._robot.is_connected:
            return self._halted("机械臂未连接，无法确认物块去向")
        carried = await self._inspect_carried("target", state, motion=motion)
        if carried is None:
            return self._failed("无可用双观察点，携带证据不可得，本步记失败不猜去向")
        if carried.inspection.state == "carried":
            # 证明仍持有（release 回执 ≠ 物理释放，issue #207）：走原位检查归还
            self._log("agent", "recovery_still_carried", "释放指令后块仍在工具上，转原位归还流程")
            return await self._return_carried(state, motion=motion)
        if carried.inspection.state == "unknown":
            # ADR 0030-3：携带状态无法确认不再是停机理由——attempted 占用保留
            # （不写位置即无静默误放），本步记失败继续整卡
            return self._failed(
                "携带状态无法确认，本步记失败（占用保留，不二次触碰）", images=carried.inspection.image_paths
            )
        # not_carried（已脱离，双帧基线证据）：按复检帧判落点证据
        if recheck is not None and recheck.failure in LANDING_EVIDENCE_FAILURES and recheck.selected is not None:
            return RecoveryOutcome(
                kind=RecoveryDisposition.RELEASED_AT_TARGET,
                reason=f"已脱离工具且落点有证据（复检 {recheck.failure}，位置不合格不二次触碰）",
                image_paths=_images(*carried.inspection.image_paths, recheck.image_path),
            )
        return self._failed(
            "已脱离工具但落点无证据，去向不明，本步记失败",
            images=_images(*carried.inspection.image_paths, recheck.image_path if recheck is not None else None),
        )

    # ─── 流程 B：原位检查 + 归还 ───

    async def _return_carried(self, state: AssemblyStepState, *, motion: Task2Motion) -> RecoveryOutcome:
        """原位检查（empty/original_present/blocked/unknown）→ 携带证据 → 归还 → 复检。"""
        origin = state.origin
        carried_orientation = state.carried_orientation
        geometry = state.geometry
        # 前置：已完成 pick 及 GETPOSE（carried_orientation 在场）+ 原位基准 + 任务几何。
        # 抓取/放置在途（工包 F 评审修复 SP1）：place 运动中途故障时臂在下降/接近途中
        # 位置未知，不存在可证明安全的自动放回——直接 halted 不移动
        if (
            state.phase in (AssemblyPhase.PICK_IN_PROGRESS, AssemblyPhase.PLACE_IN_PROGRESS)
            or carried_orientation is None
        ):
            return self._halted("抓取/放置在途或未取得持块姿态，去向不明，停止")
        if origin is None or geometry is None:
            return self._failed("缺少原位基准或任务几何，不能自动归还，本步记失败")
        if not self._robot.is_connected:
            return self._halted("机械臂未连接，停止恢复")

        # 原位检查：本步冻结的源观察站位起（preferred/缺省主位，与序列同源）；
        # blocked/unknown 可试本区已配置子观察点复核（规格第 5 条），全部耗尽即停止
        start_waypoint = self._obs_waypoint("source")
        inspection = await self._inspect_origin(start_waypoint, origin.reference, geometry, motion=motion)
        used_waypoints = {start_waypoint}
        if inspection.state in ("blocked", "unknown"):
            for station in self._sub_stations("source"):
                self._cancel.checkpoint()
                inspection = await self._inspect_origin(station.waypoint, origin.reference, geometry, motion=motion)
                used_waypoints.add(station.waypoint)
                if inspection.state not in ("blocked", "unknown"):
                    break

        if inspection.state == "original_present":
            return RecoveryOutcome(
                kind=RecoveryDisposition.NOT_PICKED,
                reason="原位仍有同色同规格原块（未拾取或已落回），不释放不再抓",
                image_paths=_images(inspection.image_path),
            )
        if inspection.state != "empty":
            return self._failed(
                f"原位状态 {inspection.state}，不猜安全释放点，本步记失败（块留吸盘，后续步抓取自然失败不连锁误放）",
                images=_images(inspection.image_path),
            )

        # empty：携带两帧基线（帧 A 复用原位检查帧，帧 B 换一个观察点）
        carried = await self._inspect_carried(
            "source",
            state,
            motion=motion,
            frame_a=(inspection.image_path, inspection.capture_pose),
            used=used_waypoints,
        )
        if carried is None:
            return self._failed(
                "无第二观察点，携带证据不可得，不在原位盲目释放，本步记失败", images=_images(inspection.image_path)
            )
        if carried.inspection.state != "carried":
            return self._failed(
                f"原位已空但携带证据为 {carried.inspection.state}，块去向不明，不释放，本步记失败",
                images=_images(inspection.image_path, *carried.inspection.image_paths),
            )

        # 归还：源顶 T+H（不减抓取 press_m）、原始源角、origin 原始 xy
        target = self._return_target(origin, geometry)
        if not await motion.return_to_source(target, carried_orientation):
            return self._halted("归还原位运动未完成", images=_images(*carried.inspection.image_paths))

        # 抬升后回源主观察位按 SOURCE_BLOCK 表面复检
        self._cancel.checkpoint()
        recheck = await self._measure_returned(state, origin, geometry, motion=motion)
        if recheck.failure is None or recheck.failure == "angle_out_of_tolerance":
            return RecoveryOutcome(
                kind=RecoveryDisposition.RETURNED,
                reason="已归还原位（SOURCE_BLOCK 表面复检通过）",
                image_paths=_images(*carried.inspection.image_paths, recheck.image_path),
            )
        return self._failed(
            f"归还未通过复检（{recheck.failure}），不触碰修正已放块，本步记失败",
            images=_images(*carried.inspection.image_paths, recheck.image_path),
        )

    # ─── 观察与测量辅助 ───

    async def _inspect_origin(
        self, waypoint: str, reference: OriginReference, geometry: TaskGeometry, *, motion: Task2Motion
    ) -> OriginInspection:
        """到指定源区观察位采图做原位检查（真实 GETPOSE + C 的判定算法）。"""
        await self._goto_obs(waypoint, "source", motion)
        self._cancel.checkpoint()
        pose = await self._robot.get_pose()
        return await self._vision.inspect_source_origin(reference, pose, waypoint=waypoint, geometry=geometry)

    async def _inspect_carried(
        self,
        area: Literal["source", "target"],
        state: AssemblyStepState,
        *,
        motion: Task2Motion,
        frame_a: tuple[str, RobotPose] | None = None,
        used: set[str] | None = None,
    ) -> _CarriedFrames | None:
        """携带两帧基线检查：帧 A（可复用在场帧）+ 帧 B（另一观察点横向基线）。

        两观察点保持同姿态、有横向基线（下限由 C 的 CarriedInspectionPolicy
        把关）；无可用第二点返回 None（不猜）。
        """
        if frame_a is not None:
            first = CarriedObservationFrame(image_path=frame_a[0], capture_pose=frame_a[1], waypoint="")
        else:
            first = await self._capture_frame(area, motion)
            if first is None:
                return None
        used = used if used is not None else {first.waypoint}
        second: CarriedObservationFrame | None = None
        for waypoint in self._alternative_waypoints(area, used):
            second = await self._capture_frame(area, motion, waypoint=waypoint)
            if second is not None:
                break
        if second is None:
            return None
        inspection = await self._vision.inspect_carried_block(
            to_zh(state.task.block_color), (first, second), geometry=self._require_geometry(state)
        )
        return _CarriedFrames(inspection=inspection, first=first, second=second)

    async def _capture_frame(
        self, area: Literal["source", "target"], motion: Task2Motion, *, waypoint: str | None = None
    ) -> CarriedObservationFrame | None:
        """在指定观察点拍一帧（帧 = 已拍好的图 + 真实 GETPOSE + 点位名）。"""
        point = waypoint or self._obs_waypoint(area)
        await self._goto_obs(point, area, motion)
        self._cancel.checkpoint()
        pose = await self._robot.get_pose()
        image_path = await self._vision.capture_task_card()
        if not image_path:
            return None
        return CarriedObservationFrame(image_path=image_path, capture_pose=pose, waypoint=point)

    def _alternative_waypoints(self, area: Literal["source", "target"], used: set[str]) -> list[str]:
        """携带检查第二帧候选点：本区子观察点（配置顺序）优先，再回落本步观察站位。"""
        candidates = [station.waypoint for station in self._sub_stations(area) if station.waypoint not in used]
        main = self._obs_waypoint(area)
        if main not in used:
            candidates.append(main)
        return candidates

    def _return_target(self, origin: PickOrigin, geometry: TaskGeometry) -> PickTarget:
        """归还目标：z = 源顶 T+H（不减抓取 press_m）；角取原始源角；xy 用 origin 原始记录。"""
        return PickTarget(
            x=origin.position[0],
            y=origin.position[1],
            z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK),
            angle_deg=origin.angle_deg,
            capture_pose=origin.reference.capture_pose,
        )

    async def _measure_returned(
        self, state: AssemblyStepState, origin: PickOrigin, geometry: TaskGeometry, *, motion: Task2Motion
    ) -> SurfaceMeasurement:
        """归还后复检：回本步源观察站位，SOURCE_BLOCK 表面口径、期望点 = origin 原始位置。"""
        waypoint = self._obs_waypoint("source")
        await self._goto_obs(waypoint, "source", motion)
        self._cancel.checkpoint()
        color = to_zh(state.task.block_color)
        if self._measurement is not None:
            return await self._measurement.measure_on_surface(
                color,
                waypoint=waypoint,
                geometry=geometry,
                surface=ObservationSurface.SOURCE_BLOCK,
                expected_xy=origin.position,
                motion=motion,
            )
        pose = await self._robot.get_pose()
        return await self._vision.measure_block_on_surface(
            color,
            pose,
            waypoint=waypoint,
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            expected_xy=origin.position,
        )

    async def _goto_obs(self, waypoint: str, area: Literal["source", "target"], motion: Task2Motion) -> None:
        """移动到观察点（动作选择与跳过判定复用 sequence 公共单点）；未完成即硬故障。"""
        move = obs_move_for(waypoint, area, motion, reobserve=area == "target")
        ok = await goto_observation(self._robot, self._log, waypoint, move)
        if not ok:
            raise RobotCommandError(f"移动到观察点 {waypoint} 未完成，停止恢复")

    def _obs_waypoint(self, area: Literal["source", "target"]) -> str:
        """本步观察站位（示教点位名）：首选观察位（issue #341）优先，与序列同源。"""
        return resolve_obs_station(self._workspace, area)[0]

    def _sub_stations(self, area: Literal["source", "target"]) -> list[MappingStation]:
        """本区子观察点（本步观察站位之外，配置顺序）；未接线 stations 返回空。"""
        if self._stations is None:
            return []
        main = self._obs_waypoint(area)
        return [station for station in self._stations.stations(area) if station.waypoint != main]

    def _require_geometry(self, state: AssemblyStepState) -> TaskGeometry:
        if state.geometry is None:
            raise GeometryChangedError("本步无任务几何快照，携带检查无从解算")
        return state.geometry

    def _halted(self, reason: str, *, images: tuple[str, ...] = ()) -> RecoveryOutcome:
        """构造 halted 处置：保留吸盘状态，等待人工确认/显式复位（仅物理安全域）。"""
        return RecoveryOutcome(kind=RecoveryDisposition.HALTED, reason=reason, image_paths=images)

    def _failed(self, reason: str, *, images: tuple[str, ...] = ()) -> RecoveryOutcome:
        """构造 failed 处置（ADR 0030-3）：本步记失败继续整卡，业务路径不再停机。"""
        return RecoveryOutcome(kind=RecoveryDisposition.FAILED, reason=reason, image_paths=images)


class _CarriedFrames:
    """携带检查的帧对与判定结果（内部传递束）。"""

    def __init__(self, inspection: CarriedInspection, first: CarriedObservationFrame, second: CarriedObservationFrame):
        self.inspection = inspection
        self.first = first
        self.second = second


def _images(*paths: str | None) -> tuple[str, ...]:
    """图像证据去空去重。"""
    return tuple(dict.fromkeys(path for path in paths if path))


__all__ = ["AssemblyRecovery", "HARD_FAULT_EXCEPTIONS", "is_hard_fault"]
