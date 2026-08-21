"""工具刚体标定会话：吸盘垂直度 ΔR，一次会话出吸盘姿态平行度参数。

ΔR 阶段（issue #268 / #254）：吸块后人工点动 roll/pitch 至块底面∥台面，解算 ΔR。
流程：操作工先用任意手段吸住一个块并提到安全高度（本服务不自动抓放）→
start（确认现场）→ jog（仅旋转，相对起始姿态 45° 硬边界）→ confirm（解算落盘 +
触发失效链：六自由度样本与补偿经验经指纹机制自动作废）。

尖点标定（t̄）已下线（issue #648）：抓取 rz 锁定到观察位 rz 后杯尖偏心退化为
世界系常量，被 anchor 基准与放置学习天然吸收，不再需要显式测量与补偿。
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from embodied_agent.calibration.verticality import VerticalityStore, measure_tilt_correction
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.operation_gate import RobotOperationBusyError, RobotOperationGate
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rpy_to_quaternion

SOURCE_WAYPOINT = SOURCE_AREA_OBS
ROTATION_STEPS_DEG = (0.1, 0.5, 1.0, 2.0, 5.0)
JOG_ROTATION_LIMIT_DEG = 45.0


class VerticalityStage(Enum):
    IDLE = "idle"
    JOGGING = "jogging"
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
    stage: VerticalityStage = VerticalityStage.IDLE
    start_pose: RobotPose | None = None
    current_pose: RobotPose | None = None
    error: str | None = None


class VerticalityCalibrationService:
    """垂直度标定深模块；REST adapter 只做请求校验和错误转换。"""

    def __init__(
        self,
        *,
        robot,
        waypoints,
        store: VerticalityStore,
        config: AppConfig,
        motion,
        is_task_busy: Callable[[], bool],
        operation_gate: RobotOperationGate | None = None,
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
        self._operation_gate = operation_gate
        self._on_change = on_change
        self._logger = logger
        # 热路径只读内存快照（同 ΔT_mean 的 current_correction 惯例），确认/删除后刷新
        self._cached_correction = self._store.load()
        marker = self._store.load_session_marker()
        self._session = VerticalitySession(
            stage=VerticalityStage.RECOVERY_REQUIRED if marker else VerticalityStage.IDLE,
            error="backend_restarted" if marker else None,
        )
        self._lock = asyncio.Lock()
        if marker and self._operation_gate is not None:
            self._operation_gate.acquire("verticality")

    # ─── 状态出口 ───

    def current_correction(self):
        """垂直度校正读取器（robot 合成热路径注入点）；未标定返回 None。"""
        return self._cached_correction

    def status_view(self) -> dict[str, Any]:
        session = self._session
        correction = self._cached_correction
        reference = self._store.reference()
        return {
            "stage": session.stage.value,
            "error": session.error,
            "rotation_steps_deg": list(ROTATION_STEPS_DEG),
            "rotation_limit_deg": JOG_ROTATION_LIMIT_DEG,
            "boundary_remaining_deg": self._boundary_remaining(),
            "current_pose_rpy_deg": self._current_rpy(),
            "current_pose_xyz_mm": self._current_xyz_mm(),
            "calibrated": correction is not None,
            "correction_angle_deg": correction.angle_deg if correction is not None else None,
            "reference": (reference or {}).get("reference"),
            "measured_at": (reference or {}).get("measured_at"),
        }

    def is_active(self) -> bool:
        return self._session.stage in (
            VerticalityStage.JOGGING,
            VerticalityStage.RECOVERY_REQUIRED,
        )

    def _boundary_remaining(self) -> float | None:
        session = self._session
        if session.stage is not VerticalityStage.JOGGING or session.start_pose is None or session.current_pose is None:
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

    # ─── 会话生命周期 ───

    @logged("verticality")
    async def start(self, *, scene_confirmed: bool) -> dict[str, Any]:
        async with self._lock:
            if self._session.stage is not VerticalityStage.IDLE:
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
                if self._operation_gate is not None:
                    self._operation_gate.acquire("verticality")
            except RobotOperationBusyError as exc:
                raise VerticalityCalibrationError(str(exc), status_code=409, reason="task_busy") from exc
            try:
                self._motion = await self._motion_manager.start_placement()  # 复用放置会话的旋转点动语义
                start_pose = await self._robot.get_pose()
                self._session = VerticalitySession(
                    stage=VerticalityStage.JOGGING, start_pose=start_pose, current_pose=start_pose
                )
                await asyncio.to_thread(self._store.save_session_marker, {"stage": "jogging", "held": True})
            except BaseException:
                self._session = VerticalitySession()
                self._motion = None
                if self._operation_gate is not None:
                    self._operation_gate.release("verticality")
                raise
        return self.status_view()

    @logged("verticality")
    async def jog(self, *, axis: str, direction: int, rotation_step_deg: float) -> dict[str, Any]:
        async with self._lock:
            session = self._session
            if session.stage is not VerticalityStage.JOGGING:
                raise VerticalityCalibrationError("当前会话不在点动阶段", status_code=409, reason="not_jogging")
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

    @logged("verticality")
    async def confirm(self) -> dict[str, Any]:
        async with self._lock:
            if self._session.stage is not VerticalityStage.JOGGING:
                raise VerticalityCalibrationError("当前会话不在点动阶段", status_code=409, reason="not_jogging")
            pose = await self._robot.get_pose()
            reference_pose = self._waypoints.get(SOURCE_WAYPOINT)
            reference_q = rpy_to_quaternion(reference_pose.rx, reference_pose.ry, pose.rz)
            correction = measure_tilt_correction(reference_quaternion=reference_q, jogged_quaternion=pose.quaternion)
            await asyncio.to_thread(
                self._store.save,
                correction,
                reference={
                    "waypoint": SOURCE_WAYPOINT,
                    "rx_deg": math.degrees(reference_pose.rx),
                    "ry_deg": math.degrees(reference_pose.ry),
                },
            )
            await asyncio.to_thread(self._store.clear_session_marker)
            self._cached_correction = correction
            if self._operation_gate is not None:
                self._operation_gate.release("verticality")
            self._session = VerticalitySession(stage=VerticalityStage.COMPLETE, current_pose=pose)
            self._motion = None
        if self._on_change is not None:
            self._on_change()  # 失效链：六自由度样本与补偿经验按指纹自动作废（下游服务刷新缓存）
        if self._logger is not None:
            self._logger.log(
                "verticality",
                "verticality_confirmed",
                f"垂直度校正已落盘（倾斜 {correction.angle_deg:.2f}°），六自由度样本与补偿经验已作废",
            )
        return self.status_view()

    @logged("verticality")
    async def cancel(self) -> dict[str, Any]:
        async with self._lock:
            if self._session.stage is VerticalityStage.RECOVERY_REQUIRED:
                # 恢复态未持有运动：取消等价于人工确认现场已恢复
                if self._operation_gate is not None:
                    self._operation_gate.release("verticality")
                await asyncio.to_thread(self._store.clear_session_marker)
                self._session = VerticalitySession()
                self._motion = None
                return self.status_view()
            if self._session.stage is not VerticalityStage.JOGGING:
                raise VerticalityCalibrationError("当前会话不可取消", status_code=409, reason="not_cancellable")
            await asyncio.to_thread(self._store.clear_session_marker)
            if self._operation_gate is not None:
                self._operation_gate.release("verticality")
            self._session = VerticalitySession()
            self._motion = None
        return self.status_view()

    async def end(self) -> dict[str, Any]:
        async with self._lock:
            if self._session.stage is not VerticalityStage.COMPLETE:
                raise VerticalityCalibrationError("当前会话不在完成态", status_code=409, reason="not_complete")
            self._session = VerticalitySession()
        return self.status_view()

    async def resolve_recovery(self) -> dict[str, Any]:
        """后端重启后的恢复确认：人工已确认现场安全，释放占用。"""
        async with self._lock:
            if self._session.stage is not VerticalityStage.RECOVERY_REQUIRED:
                raise VerticalityCalibrationError("当前会话不在恢复态", status_code=409, reason="not_recovery")
            if self._operation_gate is not None:
                self._operation_gate.release("verticality")
            await asyncio.to_thread(self._store.clear_session_marker)
            self._session = VerticalitySession()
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
    "VerticalityCalibrationError",
    "VerticalityCalibrationService",
    "VerticalityStage",
]
