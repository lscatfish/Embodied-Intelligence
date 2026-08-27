# SPDX-License-Identifier: Apache-2.0
"""工具刚体标定会话：吸盘垂直度 ΔR，一次会话出吸盘姿态平行度参数。

ΔR 阶段（issue #268 / #254）：吸块后人工点动 roll/pitch 至块底面∥台面，解算 ΔR。
流程：操作工先用任意手段吸住一个块并提到安全高度（本服务不自动抓放）→
start（确认现场）→ jog（旁路点动，仅旋转，相对起始姿态 45° 硬边界）→
confirm（解算落盘 + 触发失效链：六自由度样本与补偿经验经指纹机制自动作废）。

尖点标定（t̄）已下线（issue #648）：抓取 rz 锁定到观察位 rz 后杯尖偏心退化为
世界系常量，被 anchor 基准与放置学习天然吸收，不再需要显式测量与补偿。

序列引擎形态（issue #672 期 3 PR-C）：流程 = 显式动作序列 ``VERTICALITY_SEQUENCE``
（单步 ``jogging`` 点动校准步——jog 是旁路就位、confirm 单次解算落盘即 done，
照现状单阶段语义不加确认层级；步骤 id 与旧 stage 值一致，对外 ``stage`` 字段由
游标派生保持前端语义连续）。会话状态与序列游标由本服务对象持有（引擎不持久化，
#672 裁决 4）；断线恢复走既有 marker 机制、语义逐位保持：start 写 marker
``{stage:"jogging", held:true}`` → 重启命中进 RECOVERY_REQUIRED 并抢占 gate →
人工 ``resolve_recovery`` / ``cancel`` 释放。恢复态是服务级阶段、包裹在序列之外
（不进序列，恢复后新会话从序列头开始）。
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.calibration.verticality.math import VerticalityStore, measure_tilt_correction
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.motion_hub import MotionBusyError, MotionControlHub
from robot_protocol.compensation_math import RigidCorrection
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rpy_to_quaternion
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

SOURCE_WAYPOINT = SOURCE_AREA_OBS
ROTATION_STEPS_DEG = (0.1, 0.5, 1.0, 2.0, 5.0)
JOG_ROTATION_LIMIT_DEG = 45.0


class VerticalityStage(Enum):
    """服务级生命周期（序列外状态 + 序列活跃内部态）。

    对外 ``stage`` 字段 = SEQUENCING 时由游标派生（当前步骤 id，即 "jogging"），
    否则取本枚举值——值域与旧 stage 词表逐位一致（前端语义连续）。
    """

    IDLE = "idle"
    SEQUENCING = "sequencing"  # 内部态：序列进行中（对外不露出，派生为步骤 id）
    COMPLETE = "complete"
    RECOVERY_REQUIRED = "recovery_required"


class VerticalityCalibrationError(RuntimeError):
    """垂直度标定可展示业务错误。"""

    def __init__(self, detail: str, *, status_code: int = 400, reason: str = "invalid_operation") -> None:
        self.detail = detail
        self.status_code = status_code
        self.reason = reason
        super().__init__(detail)


@dataclass
class VerticalitySession:
    """一次垂直度标定会话的全量状态（序列步骤间的唯一传递通道，规范 §2.2 硬条款 1）。

    序列相位不落字段（jogging 活跃由服务持有的 SequenceRunner 游标派生）；
    ``correction`` 是 jogging 步确认产物，服务收尾时读它刷新缓存与失效链。
    """

    lifecycle: VerticalityStage = VerticalityStage.IDLE
    start_pose: RobotPose | None = None
    current_pose: RobotPose | None = None
    correction: RigidCorrection | None = None
    error: str | None = None


@dataclass(frozen=True)
class VerticalityStepDeps:
    """verticality 序列步骤依赖束（会话级注入）。

    统一构造签名使 ``VERTICALITY_SEQUENCE`` 可逐类实例化（序列即数据）；
    步骤零会话状态——全部会话状态在 ``VerticalitySession``（ctx）上。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询（解算参考姿态取源区观察位）
    store: VerticalityStore  # 校正持久化


class JogMeasureStep(CalibrationStep):
    """点动校准步（必需单点步）：jog 旁路点动就位，confirm 单次解算落盘。

    确认语义（原 service.confirm）：GETPOSE → 参考姿态 R_nom(rx_参考, ry_参考,
    rz_确认) → ΔR = R_nom⁻¹·R_jog → ``store.save``（reference 记源区观察位）。
    marker 清除、gate 释放、缓存刷新与失效链触发由服务在游标推进后统一收尾
    （顺序与原 confirm 逐位一致）。
    """

    id = "jogging"  # 与旧 stage 值一致（游标派生 stage 保持前端语义连续）
    label = "点动校准"
    skippable = False

    def __init__(self, deps: VerticalityStepDeps):
        self._deps = deps

    async def confirm(self, session: VerticalitySession, payload: dict | None = None) -> dict:
        deps = self._deps
        pose = await deps.robot.get_pose()
        reference_pose = deps.waypoints.get(SOURCE_WAYPOINT)
        reference_q = rpy_to_quaternion(reference_pose.rx, reference_pose.ry, pose.rz)
        correction = measure_tilt_correction(reference_quaternion=reference_q, jogged_quaternion=pose.quaternion)
        session.current_pose = pose
        session.correction = correction
        await asyncio.to_thread(
            deps.store.save,
            correction,
            reference={
                "waypoint": SOURCE_WAYPOINT,
                "rx_deg": math.degrees(reference_pose.rx),
                "ry_deg": math.degrees(reference_pose.ry),
            },
        )
        return {"ok": True, "done": True, "step": self.id, "angle_deg": correction.angle_deg}

    def view(self, session: VerticalitySession) -> dict:
        return {"jog_allowed": True, "skippable": self.skippable}


# 序列即数据（issue #672 期 3 PR-C）：verticality 流程的唯一声明——单步点动校准
# （jog 旁路就位 + confirm 单次解算），必需步（无产物缺省回退路径，不可跳过）。
VERTICALITY_SEQUENCE: tuple[type[CalibrationStep], ...] = (JogMeasureStep,)


class VerticalityCalibrationService:
    """垂直度标定深模块（序列引擎形态，issue #672 期 3 PR-C）；REST adapter 只做请求校验和错误转换。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``VERTICALITY_SEQUENCE`` 实例化步骤；序列推进经 ``prepare_step`` / ``confirm_step``
    / ``skip_step``（旧 confirm 端点已删，#672 裁决 2 无兼容期）。旁路操作
    start / jog / cancel / end / resolve_recovery / delete_stored_correction 不进
    序列，留在本服务（裁决 3/4）。对外 ``stage`` 字段 = SEQUENCING 时游标派生
    （= 当前步骤 id jogging），否则生命周期值——词表与旧实现逐位一致。
    """

    def __init__(
        self,
        *,
        robot,
        waypoints,
        store: VerticalityStore,
        config: AppConfig,
        motion,
        is_task_busy: Callable[[], bool],
        motion_hub: MotionControlHub | None = None,
        on_change: Callable[[], None] | None = None,
        logger=None,
    ) -> None:
        self._robot = robot
        self._waypoints = waypoints
        self._store = store
        self._config = config
        self._motion_manager = motion
        self._motion = None
        self._is_task_busy = is_task_busy
        self._motion_hub = motion_hub
        self._on_change = on_change
        self._logger = logger
        # 热路径只读内存快照（同 ΔT_mean 的 current_correction 惯例），确认/删除后刷新
        self._cached_correction = self._store.load()
        marker = self._store.load_session_marker()
        self._session = VerticalitySession(
            lifecycle=VerticalityStage.RECOVERY_REQUIRED if marker else VerticalityStage.IDLE,
            error="backend_restarted" if marker else None,
        )
        self._runner: SequenceRunner | None = None
        self._lock = asyncio.Lock()
        if marker and self._motion_hub is not None:
            self._motion_hub.activate("verticality")
        if self._motion_hub is not None:
            # 僵持自动释放判据（issue #667 期 4c）：is_active 含 SEQUENCING 与
            # RECOVERY_REQUIRED（恢复态也是活跃占用），reconcile 不会误放
            self._motion_hub.register_liveness("verticality", self.is_active)

    # ─── 内部 ───

    def current_correction(self):
        """垂直度校正读取器（robot 合成热路径注入点）；未标定返回 None。"""
        return self._cached_correction

    def _stage_value(self) -> str:
        """对外 stage 字段：序列进行中 = 游标派生（当前步骤 id），否则生命周期值。"""
        if self._session.lifecycle is VerticalityStage.SEQUENCING and self._runner is not None:
            return self._runner.current_id or "done"
        return self._session.lifecycle.value

    def _require_sequencing(self) -> VerticalitySession:
        """序列活跃守卫（原「当前会话不在点动阶段」口径）。"""
        if (
            self._session.lifecycle is not VerticalityStage.SEQUENCING
            or self._runner is None
            or self._runner.current is None
        ):
            raise VerticalityCalibrationError("当前会话不在点动阶段", status_code=409, reason="not_jogging")
        return self._session

    def _build_sequence(self) -> tuple[CalibrationStep, ...]:
        """按 VERTICALITY_SEQUENCE 实例化本会话步骤。"""
        deps = VerticalityStepDeps(robot=self._robot, waypoints=self._waypoints, store=self._store)
        return tuple(step_cls(deps) for step_cls in VERTICALITY_SEQUENCE)

    def _aggregate(self, view: dict[str, Any]) -> dict[str, Any]:
        """就地补齐序列聚合（sequence/current/view）——runner 与会话同生命周期。"""
        if self._runner is None:
            view["sequence"] = []
            view["current"] = None
            view["view"] = {}
            return view
        aggregate = self._runner.view(self._session)
        view["sequence"] = aggregate["sequence"]
        view["current"] = aggregate["current"]
        view["view"] = aggregate["view"]
        return view

    def _boundary_remaining(self) -> float | None:
        session = self._session
        if (
            session.lifecycle is not VerticalityStage.SEQUENCING
            or session.start_pose is None
            or session.current_pose is None
        ):
            return None
        used = quaternion_angle_deg(session.start_pose.quaternion, session.current_pose.quaternion)
        return max(0.0, JOG_ROTATION_LIMIT_DEG - used)

    def _current_rpy(self) -> list[float] | None:
        pose = self._session.current_pose
        if pose is None:
            return None
        return [math.degrees(pose.rx), math.degrees(pose.ry), math.degrees(pose.rz)]

    def _current_xyz_mm(self) -> list[float] | None:
        """当前位姿 XYZ（毫米）：尖点标定 z 控高与压点对拍用。"""
        pose = self._session.current_pose
        if pose is None:
            return None
        return [pose.x * 1000.0, pose.y * 1000.0, pose.z * 1000.0]

    def _teardown(self) -> None:
        """清会话（含序列游标）与运动引用——cancel / end / resolve_recovery 共用。"""
        self._session = VerticalitySession()
        self._runner = None
        self._motion = None

    # ─── 状态出口 ───

    def _session_view_fields(self) -> dict[str, Any]:
        """会话字段（序列聚合前）：会话生命周期、点动边界与档位常量。

        与全局已落盘校正状态（calibrated/correction_angle_deg/reference/
        measured_at）拆分（issue #704）：/session 只含会话侧，根 GET /verticality
        平铺补齐全局侧（前端零改动的字段形状不变）。
        """
        session = self._session
        return {
            "stage": self._stage_value(),
            "error": session.error,
            "rotation_steps_deg": list(ROTATION_STEPS_DEG),
            "rotation_limit_deg": JOG_ROTATION_LIMIT_DEG,
            "boundary_remaining_deg": self._boundary_remaining(),
            "current_pose_rpy_deg": self._current_rpy(),
            "current_pose_xyz_mm": self._current_xyz_mm(),
        }

    def session_view(self) -> dict[str, Any]:
        """会话视图 + 序列聚合（与 placement ``/session`` 契约对齐，issue #704）。"""
        return self._aggregate(self._session_view_fields())

    def status_view(self) -> dict[str, Any]:
        """状态全量（根 GET /verticality）：会话字段 + 全局已落盘校正状态（平铺）。"""
        correction = self._cached_correction
        reference = self._store.reference()
        view = self._session_view_fields()
        view.update(
            {
                "calibrated": correction is not None,
                "correction_angle_deg": correction.angle_deg if correction is not None else None,
                "reference": (reference or {}).get("reference"),
                "measured_at": (reference or {}).get("measured_at"),
            }
        )
        return self._aggregate(view)

    def is_active(self) -> bool:
        return self._session.lifecycle in (
            VerticalityStage.SEQUENCING,
            VerticalityStage.RECOVERY_REQUIRED,
        )

    # ─── 会话生命周期 ───

    @logged("verticality")
    async def start(self, *, scene_confirmed: bool) -> dict[str, Any]:
        async with self._lock:
            if self._session.lifecycle is not VerticalityStage.IDLE:
                raise VerticalityCalibrationError(
                    "请先结束当前垂直度标定会话", status_code=409, reason="session_not_idle"
                )
            if not scene_confirmed:
                raise VerticalityCalibrationError("请先确认已吸住物块并提升到安全高度", reason="scene_unconfirmed")
            if self._is_task_busy():
                raise VerticalityCalibrationError("任务进行中，无法标定", status_code=409, reason="task_busy")
            if self._waypoints.get(SOURCE_WAYPOINT) is None:
                raise VerticalityCalibrationError(
                    "源区观察位未示教，请先在点位与校核页示教", status_code=409, reason="waypoint_missing"
                )
            if not await self._robot.probe():
                raise VerticalityCalibrationError("机械臂不在线", status_code=409, reason="robot_unavailable")
            try:
                if self._motion_hub is not None:
                    self._motion_hub.activate("verticality")
            except MotionBusyError as exc:
                raise VerticalityCalibrationError(str(exc), status_code=409, reason="task_busy") from exc
            try:
                self._motion = await self._motion_manager.start_placement()  # 复用放置会话的旋转点动语义
                start_pose = await self._robot.get_pose()
                self._session = VerticalitySession(
                    lifecycle=VerticalityStage.SEQUENCING, start_pose=start_pose, current_pose=start_pose
                )
                self._runner = SequenceRunner(self._build_sequence())
                await asyncio.to_thread(self._store.save_session_marker, {"stage": self._stage_value(), "held": True})
            except BaseException:
                self._teardown()
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("verticality")
                raise
        return self.status_view()

    @logged("verticality")
    async def jog(self, *, axis: str, direction: int, rotation_step_deg: float) -> dict[str, Any]:
        async with self._lock:
            session = self._require_sequencing()
            if direction not in (-1, 1):
                raise VerticalityCalibrationError("direction 必须为 -1 或 1")
            if axis not in ("roll", "pitch", "yaw"):
                raise VerticalityCalibrationError("axis 必须为 roll/pitch/yaw（垂直度标定不平移）")
            if rotation_step_deg not in ROTATION_STEPS_DEG:
                raise VerticalityCalibrationError("无效的旋转步长")
            current = await self._robot.get_pose()
            delta_rad = math.radians(direction * rotation_step_deg)
            deltas = {"roll": 0.0, "pitch": 0.0, "yaw": 0.0}
            deltas[axis] = delta_rad
            candidate_q = rpy_to_quaternion(
                current.rx + deltas["roll"], current.ry + deltas["pitch"], current.rz + deltas["yaw"]
            )
            if (
                session.start_pose is not None
                and quaternion_angle_deg(candidate_q, session.start_pose.quaternion) > JOG_ROTATION_LIMIT_DEG + 1e-9
            ):
                raise VerticalityCalibrationError(
                    f"拟执行点动超过 {JOG_ROTATION_LIMIT_DEG:.0f}° 会话安全边界",
                    status_code=409,
                    reason="motion_limit",
                )
            if self._motion is None:
                raise VerticalityCalibrationError("运动会话未建立", status_code=409, reason="motion_missing")
            await self._motion.jog_rotation(deltas["roll"], deltas["pitch"], deltas["yaw"])
            session.current_pose = await self._robot.get_pose()  # 以真值刷新，不在前端累计
            return self.status_view()

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """当前步骤就位（jogging 步为人工点动就位，基类缺省无操作）；不推进游标。"""
        async with self._lock:
            self._require_sequencing()
            try:
                await self._runner.prepare_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise VerticalityCalibrationError(str(exc), status_code=409, reason="not_jogging") from exc
            return self.status_view()

    @logged("verticality")
    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """确认推进：jogging 步单次 confirm 即解算落盘（done=True，序列完成）。

        收尾语义与原 confirm 逐位一致：步骤内解算+落盘 → 清 marker → 刷缓存 →
        释放 gate → COMPLETE（终态保留会话与 runner，供结果展示与 end 收口）；
        失效链回调与日志在锁外触发（原顺序）。
        """
        async with self._lock:
            self._require_sequencing()
            try:
                result = await self._runner.confirm_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise VerticalityCalibrationError(str(exc), status_code=409, reason="not_jogging") from exc
            correction = None
            if result.get("done"):
                correction = self._session.correction
                await asyncio.to_thread(self._store.clear_session_marker)
                self._cached_correction = correction
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("verticality")
                self._session.lifecycle = VerticalityStage.COMPLETE
                self._motion = None
            view = self.status_view()
        if correction is not None:
            if self._on_change is not None:
                self._on_change()  # 失效链：六自由度样本与补偿经验按指纹自动作废（下游服务刷新缓存）
            if self._logger is not None:
                self._logger.log(
                    "verticality",
                    "verticality_confirmed",
                    f"垂直度校正已落盘（倾斜 {correction.angle_deg:.2f}°），六自由度样本与补偿经验已作废",
                )
        return view

    async def skip_step(self, step_id: str) -> dict[str, Any]:
        """跳过当前可选步骤（verticality 单步为必需，基类 400 拒绝）。"""
        async with self._lock:
            self._require_sequencing()
            try:
                await self._runner.skip_step(self._session, step_id)
            except SequenceError as exc:
                raise VerticalityCalibrationError(str(exc)) from exc
            return self.status_view()

    @logged("verticality")
    async def cancel(self) -> dict[str, Any]:
        async with self._lock:
            if self._session.lifecycle is VerticalityStage.RECOVERY_REQUIRED:
                # 恢复态未持有运动：取消等价于人工确认现场已恢复
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("verticality")
                await asyncio.to_thread(self._store.clear_session_marker)
                self._teardown()
                return self.status_view()
            if self._session.lifecycle is not VerticalityStage.SEQUENCING:
                raise VerticalityCalibrationError("当前会话不可取消", status_code=409, reason="not_cancellable")
            await asyncio.to_thread(self._store.clear_session_marker)
            if self._motion_hub is not None:
                self._motion_hub.deactivate("verticality")
            self._teardown()
        return self.status_view()

    async def end(self) -> dict[str, Any]:
        async with self._lock:
            if self._session.lifecycle is not VerticalityStage.COMPLETE:
                raise VerticalityCalibrationError("当前会话不在完成态", status_code=409, reason="not_complete")
            self._teardown()
        return self.status_view()

    async def resolve_recovery(self) -> dict[str, Any]:
        """后端重启后的恢复确认：人工已确认现场安全，释放占用。"""
        async with self._lock:
            if self._session.lifecycle is not VerticalityStage.RECOVERY_REQUIRED:
                raise VerticalityCalibrationError("当前会话不在恢复态", status_code=409, reason="not_recovery")
            if self._motion_hub is not None:
                self._motion_hub.deactivate("verticality")
            await asyncio.to_thread(self._store.clear_session_marker)
            self._teardown()
        return self.status_view()

    # ─── 已落盘数据删除（issue #647） ───
    # 服务端二次确认（对齐放置校正删样本的 confirmed 惯例，issue #647 评审 J2）；
    # 仅会话空闲/完成态可用（is_active 守卫，评审 J3），进行中拒绝。
    # store.delete 自带 missing_ok，未标定时删除幂等不报错。

    @logged("verticality")
    async def delete_stored_correction(self, *, confirmed: bool) -> dict[str, Any]:
        """删除已保存的垂直度校正；缓存与失效链一并刷新。"""
        async with self._lock:
            if not confirmed:
                raise VerticalityCalibrationError(
                    "永久删除垂直度校正需要二次确认", status_code=409, reason="confirmation_required"
                )
            if self.is_active():
                raise VerticalityCalibrationError(
                    "会话进行中，无法删除垂直度校正", status_code=409, reason="session_active"
                )
            await asyncio.to_thread(self._store.delete)
            self._cached_correction = None
        if self._on_change is not None:
            self._on_change()  # 指纹变化：相关补偿样本与经验按指纹作废
        if self._logger is not None:
            self._logger.log("verticality", "verticality_correction_deleted", "垂直度校正已删除")
        return self.status_view()


__all__ = [
    "JogMeasureStep",
    "VERTICALITY_SEQUENCE",
    "VerticalityCalibrationError",
    "VerticalityCalibrationService",
    "VerticalitySession",
    "VerticalityStage",
    "VerticalityStepDeps",
]
