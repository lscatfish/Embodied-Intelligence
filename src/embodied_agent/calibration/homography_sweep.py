"""全局相机模型标定会话服务（issue #590；#649 收口为纯模型会话，槽底/台面拆到 plane_session）。

一次会话产出全局相机模型并直接发布（平面存档缺省，模块 2 另行标定）：

1. anchor：吸盘抵住托盘槽内标定块顶面确认 → 块顶接触高度（触摸帧基准）；
2. tip（可选，issue #658）：杯尖偏心双触测量——臂命令到 anchor 点上方、
   观察位 rz ±45° 的 ΔR 校正姿态，人工 z 向点动各触一次，解算杯尖水平偏心 w
   （生产抓取就近对正后偏心随 rz 旋转，无 w 则抓取回退置零）；
3. sweep：多档高度（标准 / +5cm / +10cm，可配）各扫一遍网格——抬高档步距按
   距离比例放大（方块轨迹铺满画面，畸变信号集中在边缘）；检测目标 = 标定块
   彩色顶面；点对合成沿用平移恒等式 world = F + (P_obs − P_i)；
4. review：人工剔除误识别点；
5. finish：求解模型（含畸变自标定，结构化 DLT + Nelder-Mead）→ 质量闸 →
   直接发布相机模型（平面存档缺省，issue #649 拆出独立平面标定模块）。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.camera_model_store import CameraModelStore, effective_camera_model
from embodied_agent.calibration.capture_utils import CaptureError, capture_task_card, detect_frame
from embodied_agent.calibration.cup_eccentricity import CupEccentricityError, solve_cup_eccentricity
from embodied_agent.calibration.grid_shapes import DEFAULT_SHAPE, GridShape, resolve_shape
from embodied_agent.calibration.placement import RigidCorrection, apply_correction
from embodied_agent.calibration.plane_session import JOG_TRANSLATION_STEPS_MM
from embodied_agent.calibration.sweep_reachability import (
    ESTIMATED_ANCHOR_DROP_M,
    describe_gate_failure,
    find_unreachable,
    max_grid_step_mm,
    parse_tier_raises,
    tier_step_m,
)
from embodied_agent.config import AppConfig
from embodied_agent.motion.optical_centering import centered_capture_pose
from embodied_agent.vision.opencv.camera_model import GlobalCameraModel, SweepTier
from embodied_agent.vision.opencv.detection_service import DetectionService
from robot_protocol.pose import RobotPose, rpy_to_quaternion

# 每档最少确认点数（结构化 DLT 需要跨档共享约束；与模型的下限一致）
_MIN_POINTS_PER_TIER = 6
# finish 质量闸阈值（px）：在参考宽度下标定，按实际图宽等比换算（issue #644——
# #641 分辨率 1280→3072 后同一物理误差像素数 ×2.4，旧绝对阈值误拦合格数据）。
# #639 复审裁决：阈值大幅放宽到名义保留——跨档一致性指标对量化噪声敏感
# （实测上限 7px），1.0px 定标于 1280 时代、无物理依据，闸只拦灾难性数据；
# 保留闸结构而非删除，方便日后定标回收（10.0px@1280 ≈ 3072 下 24px）。
QUALITY_GATE_PX = 10.0
GATE_REFERENCE_WIDTH_PX = 1280

# 畸变可辨识性闸余量（issue #670 期 1，改善量判据）：解畸变相对零畸变的重投影改善
# 须超过重投影噪声才可信——否则畸变解把噪声当信号拟合（不可辨识）。依据 2026-08-21
# 现场 27 点重放：零畸变 0.7315px → 解畸变 0.6384px，改善仅 0.09px < 噪声 0.64px
# 属噪声拟合，外推致远槽 1~3mm 径向系统偏差。旧「效应 ~0.5px」口径（仅估径向项、
# 漏切向 p1/p2）已废弃。
DISTORTION_IDENTIFIABILITY_MARGIN = 1.0

# 杯尖偏心双触（issue #658）：两触摸姿态相对观察位 rz 各偏 45°（相对彼此 90°）——
# 现场物理约束：从观察位直接转 90° 会撞相机/机械臂
TIP_TOUCH_YAW_OFFSET_RAD = math.pi / 4.0
# 双触就位高度：anchor 块顶上方的安全余量（人工 z 向点动接触的行程）
TIP_TOUCH_CLEARANCE_M = 0.05
# 触摸确认的 z 窗口：与 anchor 块顶接触高度的容许差（宽松挡「没降下去」，严丝合缝
# 由 solve 的双触 z 一致性守卫兜底）
TIP_TOUCH_Z_WINDOW_M = 0.008

# 扫点覆盖度警告比例（issue #670 期 2）：入账户对像素到主点的最大半径低于
# 该比例 × 图宽 → 远场单应/畸变外推无约束，警告引导铺满视野（只警告不阻断，
# 与期 1 可辨识性闸互补——闸保不犯错，警告引导铺满）。3072 图宽下 ≈1382px，
# 依据期 2 现场目标：覆盖半径 ≥1200px。
COVERAGE_WARN_RATIO = 0.45


class HomographySessionError(Exception):
    """会话层错误：路由转换为 HTTPException（status_code + detail 保持 API 契约）。"""

    def __init__(self, detail: Any, status_code: int = 400):
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code


@dataclass
class SweepRecord:
    """逐点记录。status: pending=待扫 / confirmed=检测确认 / skipped=失败或剔除。"""

    status: str = "pending"
    pixel_xy: list[float] | None = None
    world_xy: list[float] | None = None
    image_filename: str | None = None
    detection: dict | None = None
    fail_reason: str | None = None
    excluded: bool = False  # 人工剔除标记（与检测失败区分，前端重扫判定用）

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "pixel_xy": self.pixel_xy,
            "world_xy": self.world_xy,
            "image_filename": self.image_filename,
            "detection": self.detection,
            "fail_reason": self.fail_reason,
            "excluded": self.excluded,
        }

    def confirm(self, det: dict, world_xy: list[float], color: str) -> None:
        """检测命中：记录像素/世界点对与检测证据（重扫时复位人工剔除标记）。"""
        self.status = "confirmed"
        self.pixel_xy = [det["center_u"], det["center_v"]]
        self.world_xy = world_xy
        self.detection = {
            "center_u": det["center_u"],
            "center_v": det["center_v"],
            "angle_deg": det["angle_deg"],
            "area": det["area"],
            "corners_px": det["corners_px"],
            "color": color,
        }
        self.fail_reason = None
        self.excluded = False

    def mark_skipped(self, fail_reason: str) -> None:
        """检测失败：清空点对与证据（重扫时复位人工剔除标记）。"""
        self.status = "skipped"
        self.pixel_xy = None
        self.world_xy = None
        self.detection = None
        self.fail_reason = fail_reason
        self.excluded = False

    def mark_excluded(self) -> None:
        """人工剔除（review 阶段）：置 skipped + excluded 标记（与检测失败区分）。"""
        self.status = "skipped"
        self.fail_reason = "人工剔除（误识别）"
        self.excluded = True


@dataclass
class CameraCalibrationSession:
    """一次多高度标定会话的全量状态。

    phase: anchor=待对齐确认 / tip=杯尖偏心双触（可选，issue #658） / sweep=扫点中 /
    review=待复核 / finish=求解发布（终态，发布后会话即清）。
    """

    waypoint: str
    color: str
    grid_step_mm: float
    raises_m: tuple[float, ...]
    shape: GridShape
    grid_step_y_mm: float | None = None  # Y 步长（mm，issue #670 期 2 可变长宽比）；None = 与 X 同
    anchor: dict | None = None  # anchor 对齐时法兰位姿 F {"x","y","z"}（米）
    sweep_base_pose: RobotPose | None = None  # 归中观察位（issue #670 期 2）：anchor 确认后扫点基准
    tier_index: int = 0  # 当前档序号
    point_index: int = 0  # 档内游标：下一个待扫点序号
    records: list[list[SweepRecord]] = field(default_factory=list)
    phase: str = "anchor"
    model: GlobalCameraModel | None = None
    tip_touches: dict[str, RobotPose] = field(default_factory=dict)  # "pos"/"neg" → 触摸法兰位姿
    tip_eccentricity_xy: tuple[float, float] | None = None  # 双触解算的杯尖水平偏心 w（米）

    def __post_init__(self) -> None:
        if not self.records:
            self.records = [[SweepRecord() for _ in range(self.shape.total_points)] for _ in self.raises_m]

    @property
    def total_points(self) -> int:
        """全部档总点数。"""
        return self.shape.total_points * len(self.raises_m)

    def tier_flange_z(self, obs_z: float) -> float:
        return obs_z + self.raises_m[self.tier_index]

    def tier_step_m(self, obs_z: float, *, scale: float = 0.0) -> float:
        """当前档 X 步长（米，旧单步长口径保留——预检/日志等单值消费方）。"""
        return self.tier_step_xy(obs_z, scale=scale)[0]

    def tier_step_xy(self, obs_z: float, *, scale: float = 0.0) -> tuple[float, float]:
        """当前档 (X, Y) 双步长（米，issue #670 期 2 可变长宽比）。

        Y 步长 = X 步长公式独立套用 grid_step_y_mm（None 时与 X 同值）；
        公式单点实现于 sweep_reachability.tier_step_m（与可达性判定共用，issue #632）。

        scale=0（默认配置）按几何距离比自动放大（抬高档距锚点更远、相似三角形）；
        scale>0 为固定倍率覆盖（US23 物理常数进配置）。
        """
        anchor_z = self.anchor["z"] if self.anchor else obs_z - ESTIMATED_ANCHOR_DROP_M
        step_y_mm = self.grid_step_mm if self.grid_step_y_mm is None else self.grid_step_y_mm
        return (
            tier_step_m(
                self.grid_step_mm,
                obs_z,
                anchor_z,
                self.raises_m,
                self.tier_index,
                scale=scale,
            ),
            tier_step_m(
                step_y_mm,
                obs_z,
                anchor_z,
                self.raises_m,
                self.tier_index,
                scale=scale,
            ),
        )

    def view(self) -> dict:
        """会话全量状态（前端切页恢复用）。"""
        return {
            "active": True,
            "phase": self.phase,
            "waypoint": self.waypoint,
            "color": self.color,
            "grid_step_mm": self.grid_step_mm,
            "grid_step_y_mm": self.grid_step_y_mm,
            "raises_m": list(self.raises_m),
            "shape": self.shape.name,
            "anchor": self.anchor,
            "sweep_base_pose": None if self.sweep_base_pose is None else self.sweep_base_pose.to_dict(),
            "tier_index": self.tier_index,
            "point_index": self.point_index,
            "points_per_tier": self.shape.total_points,
            "total_points": self.total_points,
            "records": [r.to_dict() for tier_records in self.records for r in tier_records],
            "model_solved": self.model is not None,
            "tip_touches": sorted(self.tip_touches.keys()),
            "tip_eccentricity_xy": (
                None if self.tip_eccentricity_xy is None else [round(v * 1000.0, 3) for v in self.tip_eccentricity_xy]
            ),
        }


class HomographySweepService:
    """多高度标定会话服务：编排锚定/多档扫点/求解发布（纯模型会话，issue #649）。

    依赖经构造注入：robot（None 时 anchor/sweep 报 503）、waypoints（点位示教查询 +
    观察位取值）、get_context（取 vision 的拍照能力）、detection（色块检测）、
    config（vision_backend 决定检测策略/焦距/档位）、logger（None 则静默）、
    camera_model_store（必填——issue #401 实例归一：生产始终注入组合根唯一实例，
    发布后的热更新经 store 订阅机制驱动）。
    """

    def __init__(
        self,
        *,
        robot=None,
        waypoints=None,
        get_context: Callable | None = None,
        detection: DetectionService | None = None,
        config: AppConfig | None = None,
        motion=None,
        logger=None,
        camera_model_store: CameraModelStore,
        verticality_correction_provider: Callable[[], RigidCorrection | None] | None = None,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._get_context = get_context
        self._detection = detection
        self._config = config
        self._motion_manager = motion
        self._motion = None  # HomographyMotion：扫点移动
        self._jog_motion = None  # PlacementMotion：会话内平移点动（issue #668）
        self._logger = logger
        self._store = camera_model_store
        # 垂直度校正提供者（issue #658）：双触就位姿态须与生产抓取同族（ΔR 右乘），
        # 解出的杯尖偏心才能直接进抓取回退；未注入/未标定按单位校正（与无 ΔR 生产一致）
        self._verticality_correction_provider = verticality_correction_provider
        self._session: CameraCalibrationSession | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> CameraCalibrationSession:
        if self._session is None:
            raise HomographySessionError("未开始标定会话")
        return self._session

    def _require_robot(self):
        if self._robot is None:
            raise HomographySessionError("机器人服务未注入", status_code=503)
        return self._robot

    def _tier_raises(self) -> tuple[float, ...]:
        raw = getattr(self._config, "camera_tier_raises_m", "0.0,0.05,0.10") if self._config else "0.0,0.05,0.10"
        try:
            return parse_tier_raises(raw)
        except ValueError as exc:
            raise HomographySessionError(str(exc)) from exc

    # ─── 会话 ───

    def session_view(self) -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。"""
        if self._session is None:
            return {"active": False}
        return self._session.view()

    async def start(
        self,
        *,
        waypoint: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        grid_step_y_mm: float | None = None,
    ) -> dict:
        """串行创建会话，避免与在途取消或扫点交错。"""
        async with self._operation_lock:
            return await self._start(
                waypoint=waypoint,
                color=color,
                grid_step_mm=grid_step_mm,
                force=force,
                shape_name=shape_name,
                grid_step_y_mm=grid_step_y_mm,
            )

    async def _start(
        self,
        *,
        waypoint: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        grid_step_y_mm: float | None = None,
    ) -> dict:
        """开始标定会话。不移动机器人——用户已用示教器把吸盘对准槽内标定块（anchor 预备位）。

        已有进行中会话时抛 409（前端弹确认后以 force=true 重试）。
        grid_step_y_mm（issue #670 期 2 可变长宽比）：Y 向基础步长，None = 与 X 同。
        """
        if self._session is not None and not force:
            raise HomographySessionError(
                {"message": "已有进行中的标定会话", "session": self.session_view()}, status_code=409
            )
        if self._waypoints.get(waypoint) is None:
            raise HomographySessionError(f"点位 {waypoint} 未示教，请先在点位与校核页示教")
        try:
            shape = resolve_shape(shape_name)
        except LookupError as exc:
            raise HomographySessionError(str(exc)) from exc
        raises = self._tier_raises()
        self._session = CameraCalibrationSession(
            waypoint=waypoint,
            color=color,
            grid_step_mm=grid_step_mm,
            raises_m=raises,
            shape=shape,
            grid_step_y_mm=grid_step_y_mm,
        )
        if self._motion_manager is None:
            self._session = None
            raise HomographySessionError("运动管理器未注入", status_code=503)
        self._motion = await self._motion_manager.start_homography()
        # 会话内平移点动（issue #668）走 PlacementMotion.jog_translation（HomographyMotion
        # 只有扫点移动；照 plane_service.jog 同路径），start 时一并建立，cancel/finish 释放
        self._jog_motion = await self._motion_manager.start_placement()
        self._log(
            "camera_model_start",
            f"多高度标定开始: {waypoint}（{color}，{len(raises)} 档 × {shape.total_points} 点，"
            f"步长 {grid_step_mm:.0f}mm，待 anchor 对齐）",
        )
        return {
            "ok": True,
            "phase": "anchor",
            "waypoint": waypoint,
            "raises_m": list(raises),
            "points_per_tier": shape.total_points,
            "total_points": shape.total_points * len(raises),
        }

    async def anchor(self) -> dict:
        """等待当前原子操作后执行 anchor。"""
        async with self._operation_lock:
            return await self._anchor()

    async def _anchor(self) -> dict:
        """anchor 对齐确认：GETPOSE 记录标定块世界坐标 F，臂自动回观察位进入扫点。

        标定块全程不动，F 的 xy 复用于全部点对；F 的 z 即块顶接触高度（触摸帧
        平面基准，全场唯一一次触摸）。F 的 xy = GETPOSE 法兰位（issue #648：抓取 rz
        锁定到观察位 rz 后杯尖偏心为世界系常量，由 anchor 基准与放置学习天然吸收，
        尖点标定已下线，不再需要杯尖化补偿）。issue #190 校验链：臂必须先降到物块
        正上方——当前 z 比观察位 z 至少低 anchor_min_drop_m（默认 50mm），否则拒绝记录。
        """
        session = self._require_session()
        if session.phase != "anchor":
            raise HomographySessionError(f"当前阶段不允许 anchor（phase={session.phase}）")
        robot = self._require_robot()
        pose = await robot.get_pose()
        obs = self._waypoints.get(session.waypoint)
        min_drop = self._config.anchor_min_drop_m
        if obs is not None and obs.z - pose.z < min_drop:
            self._log(
                "camera_model_anchor_rejected",
                f"anchor 拒绝: 当前 z={pose.z * 1000:.0f}mm 未比观察位 z={obs.z * 1000:.0f}mm 低 {min_drop * 1000:.0f}mm 以上",
            )
            raise HomographySessionError(
                f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                f"请先把臂移到标定块正上方（z 至少比观察位低 {min_drop * 1000:.0f}mm），再确认 anchor"
            )
        anchor_x, anchor_y = pose.x, pose.y
        session.anchor = {"x": anchor_x, "y": anchor_y, "z": pose.z}
        # anchor 确认后自动归中（issue #670 期 2）：以「归中观察位」为扫点基准——
        # 光轴对准标定块，网格围绕块铺满视野（零新增用户操作，首次标定也可用：
        # 无模型走 camera_to_suction_* 机械偏移 fallback，残余几 mm 对扫点无影响）
        if obs is not None:
            stored = await asyncio.to_thread(self._store.load)
            effective = effective_camera_model(
                stored, distortion_apply=bool(getattr(self._config, "camera_distortion_apply", True))
            )
            model = effective.model if effective is not None else None
            sweep_base = centered_capture_pose(
                model,
                obs,
                target_xy_m=(anchor_x, anchor_y),
                plane_touch_z_m=pose.z,
                camera_offset_xy_m=(self._config.camera_to_suction_dx, self._config.camera_to_suction_dy),
            )
            session.sweep_base_pose = sweep_base
            self._log(
                "camera_model_centered",
                f"扫点基准归中（{'模型光轴' if model is not None else '机械偏移 fallback'}）: "
                f"观察位 → 归中位平移 ({(sweep_base.x - obs.x) * 1000:+.1f},{(sweep_base.y - obs.y) * 1000:+.1f})mm",
            )
            # 可达性硬闸（issue #632）：anchor 后全部参数已知，以归中位为基准逐点判定
            # 是否超出 AUBO-i5 工作半径——不过闸 phase 保持 anchor、臂留在块顶，
            # 把标定块/观察位往基座方向挪动后直接重新 anchor 即可（会话不废）
            scale = float(getattr(self._config, "camera_tier_step_scale", 0.0)) if self._config else 0.0
            violations = find_unreachable(
                sweep_base,
                pose.z,
                grid_step_mm=session.grid_step_mm,
                grid_step_y_mm=session.grid_step_y_mm,
                raises_m=session.raises_m,
                shape=session.shape,
                scale=scale,
            )
            if violations:
                max_step = max_grid_step_mm(
                    sweep_base,
                    pose.z,
                    grid_step_mm=session.grid_step_mm,
                    raises_m=session.raises_m,
                    shape=session.shape,
                    grid_step_y_mm=session.grid_step_y_mm,
                    scale=scale,
                )
                message = describe_gate_failure(
                    violations,
                    waypoint=session.waypoint,
                    grid_step_mm=session.grid_step_mm,
                    grid_step_y_mm=session.grid_step_y_mm,
                    max_step_mm=max_step,
                )
                self._log("camera_model_anchor_rejected", message)
                raise HomographySessionError(message)
            await self._motion.return_to_base(sweep_base)
        else:
            raise HomographySessionError(f"点位 {session.waypoint} 查询失败，请重新示教后重开会话")
        session.phase = "tip"
        self._log(
            "camera_model_anchor",
            f"anchor 对齐: 标定块世界=({anchor_x * 1000:.1f},{anchor_y * 1000:.1f})mm，"
            f"块顶接触高度={pose.z:.4f}m（已回归中观察位）",
        )
        return {"ok": True, "phase": "tip", "anchor": session.anchor}

    async def tip_prepare(self, side: str) -> dict:
        """等待当前原子操作后执行双触就位。"""
        async with self._operation_lock:
            return await self._tip_prepare(side)

    async def _tip_prepare(self, side: str) -> dict:
        """杯尖双触就位（issue #658）：臂移到 anchor 点上方安全高度，姿态 = 观察位
        rx/ry + rz 偏 ±45° 并经 ΔR 校正（与生产抓取同姿态族，解出的偏心才能直接
        进抓取回退）。就位后人工 z 向点动下降接触标定块顶面，再调 tip_confirm。
        """
        session = self._require_session()
        if session.phase != "tip":
            raise HomographySessionError(f"当前阶段不允许双触就位（phase={session.phase}）")
        if side not in ("pos", "neg"):
            raise HomographySessionError("side 必须为 pos（+45°）或 neg（−45°）")
        self._require_robot()
        obs = self._waypoints.get(session.waypoint)
        sign = 1.0 if side == "pos" else -1.0
        yaw = obs.rz + sign * TIP_TOUCH_YAW_OFFSET_RAD
        qw, qx, qy, qz = rpy_to_quaternion(obs.rx, obs.ry, yaw)
        pose = RobotPose(
            x=session.anchor["x"],
            y=session.anchor["y"],
            z=session.anchor["z"] + TIP_TOUCH_CLEARANCE_M,
            qw=qw,
            qx=qx,
            qy=qy,
            qz=qz,
        )
        correction = (
            self._verticality_correction_provider() if self._verticality_correction_provider is not None else None
        )
        if correction is not None:
            pose = apply_correction(pose, correction)
        await self._motion.move_sweep(pose)
        self._log(
            "camera_model_tip_prepare",
            f"杯尖双触就位（{'+45°' if side == 'pos' else '−45°'}）：已到 anchor 点上方 "
            f"{TIP_TOUCH_CLEARANCE_M * 1000:.0f}mm，请 z 向点动下降接触标定块顶面后确认",
        )
        return {"ok": True, "phase": "tip", "side": side}

    async def tip_confirm(self, side: str) -> dict:
        """等待当前原子操作后执行双触确认。"""
        async with self._operation_lock:
            return await self._tip_confirm(side)

    async def _tip_confirm(self, side: str) -> dict:
        """记录一侧触摸（GETPOSE）；两侧齐了即解算杯尖偏心 w（守卫拒收则清空重触）。"""
        session = self._require_session()
        if session.phase != "tip":
            raise HomographySessionError(f"当前阶段不允许双触确认（phase={session.phase}）")
        if side not in ("pos", "neg"):
            raise HomographySessionError("side 必须为 pos（+45°）或 neg（−45°）")
        robot = self._require_robot()
        pose = await robot.get_pose()
        anchor_z = session.anchor["z"]
        if abs(pose.z - anchor_z) > TIP_TOUCH_Z_WINDOW_M:
            raise HomographySessionError(
                f"未触到标定块顶面：当前 z={pose.z * 1000:.1f}mm 与 anchor 接触高度 "
                f"{anchor_z * 1000:.1f}mm 差 {abs(pose.z - anchor_z) * 1000:.1f}mm"
                f"（限 ±{TIP_TOUCH_Z_WINDOW_M * 1000:.0f}mm）——请 z 向点动到接触后再确认"
            )
        session.tip_touches[side] = pose
        self._log(
            "camera_model_tip_touch",
            f"杯尖触摸记录（{'+45°' if side == 'pos' else '−45°'}）: "
            f"法兰=({pose.x * 1000:.1f},{pose.y * 1000:.1f},{pose.z * 1000:.1f})mm",
        )
        if set(session.tip_touches) == {"pos", "neg"}:
            try:
                w = solve_cup_eccentricity(session.tip_touches["pos"], session.tip_touches["neg"])
            except CupEccentricityError as exc:
                session.tip_touches = {}
                self._log("camera_model_tip_rejected", f"杯尖偏心解算拒收：{exc}")
                raise HomographySessionError(f"杯尖偏心解算拒收：{exc}——两次触摸已清空，请重新双触") from exc
            session.tip_eccentricity_xy = w
            self._log(
                "camera_model_tip_solved",
                f"杯尖水平偏心解算: w=({w[0] * 1000:+.2f},{w[1] * 1000:+.2f})mm，"
                f"|w|={math.hypot(*w) * 1000:.2f}mm（随模型发布，进内容指纹）",
            )
        return {
            "ok": True,
            "phase": "tip",
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": (
                None
                if session.tip_eccentricity_xy is None
                else [round(v * 1000.0, 3) for v in session.tip_eccentricity_xy]
            ),
        }

    async def tip_skip(self) -> dict:
        """完成或跳过双触，进入扫点相位。"""
        async with self._operation_lock:
            session = self._require_session()
            if session.phase != "tip":
                raise HomographySessionError(f"当前阶段不允许进入扫点（phase={session.phase}）")
            session.phase = "sweep"
            if session.tip_eccentricity_xy is None:
                self._log(
                    "camera_model_tip_skipped",
                    "未测量杯尖偏心：抓取回退置零（吸盘明显偏心时抓取会带旋转性偏移，建议完成双触测量）",
                )
            return {
                "ok": True,
                "phase": "sweep",
                "tip_eccentricity_xy": (
                    None
                    if session.tip_eccentricity_xy is None
                    else [round(v * 1000.0, 3) for v in session.tip_eccentricity_xy]
                ),
            }

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict:
        """会话内平移点动（issue #668）：仅 anchor/tip 相位放行。

        sweep/review 相位的网格点位由基准位姿推算，手动移位会破坏点对恒等式
        （world = F + (P_obs − P_i)）——拒绝并明确提示「扫点期间禁止点动」；
        z 向下降即满足 anchor 预备、tip 双触的触摸就位（#658 不再只能 skip）。
        运动走 PlacementMotion.jog_translation（与会话 `_motion`（HomographyMotion
        扫点移动）分离，照 plane_service.jog 同路径）；仅平移（axis x/y/z），
        步长须在 JOG_TRANSLATION_STEPS_MM 内；返回当前位姿供前端回显。
        """
        async with self._operation_lock:
            session = self._require_session()
            if session.phase not in ("anchor", "tip"):
                raise HomographySessionError(
                    "扫点期间禁止点动：sweep/review 相位网格点位由基准位姿推算，手动移位会破坏点对恒等式"
                )
            if direction not in (-1, 1):
                raise HomographySessionError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise HomographySessionError("axis 必须为 x/y/z（会话内点动仅平移）")
            if translation_step_mm not in JOG_TRANSLATION_STEPS_MM:
                raise HomographySessionError("无效的平移步长")
            if self._jog_motion is None:
                raise HomographySessionError("运动会话未建立", status_code=409)
            robot = self._require_robot()
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            pose = await robot.get_pose()  # 当前位姿（GETPOSE）供前端回显
            self._log(
                "camera_model_jog",
                f"会话内点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm（phase={session.phase}）",
            )
            return {
                "ok": True,
                "phase": session.phase,
                "pose": {"x": pose.x, "y": pose.y, "z": pose.z},
            }

    async def sweep(self, index: int | None = None) -> dict:
        """串行完成单个扫点；取消会等待该原子操作结束。"""
        async with self._operation_lock:
            return await self._sweep(index)

    async def _sweep(self, index: int | None = None) -> dict:
        """扫一个点：臂移到当前档网格位姿 → 拍照 → DetectionService 检测 → 合成点对。

        index 是全局点序号（档 × 档内序号）；检测失败自动跳过该点（前端可指定
        index 重扫）；缺省按游标顺序扫，全部档扫完进入 review 阶段。
        """
        session = self._require_session()
        if session.phase == "anchor":
            raise HomographySessionError("请先完成 anchor 对齐确认")
        if session.phase == "tip":
            raise HomographySessionError("请先完成杯尖偏心双触测量（或跳过后进入扫点）")
        robot = self._require_robot()
        points_per_tier = session.shape.total_points
        total = session.total_points
        idx = index if index is not None else session.tier_index * points_per_tier + session.point_index
        if index is None and session.phase == "review":
            raise HomographySessionError(f"{total} 点已扫完，请复核后 finish（或指定 index 重扫）")
        if not 0 <= idx < total:
            raise HomographySessionError(f"点序号越界: {idx}")
        tier_index, local_index = divmod(idx, points_per_tier)

        # 扫点基准 = anchor 归中观察位（issue #670 期 2；phase 守卫保证 tip 及之后
        # 必已 anchor 成功——sweep_base_pose 必设，缺省即内部不变量破坏）
        base = session.sweep_base_pose
        session.tier_index = tier_index
        tier_z = base.z + session.raises_m[tier_index]
        step_x_m, step_y_m = session.tier_step_xy(
            base.z, scale=float(getattr(self._config, "camera_tier_step_scale", 0.0))
        )
        dx, dy = session.shape.offsets(step_x_m, step_y_m)[local_index]
        await self._motion.move_sweep(replace(base, x=base.x + dx, y=base.y + dy, z=tier_z))
        pose_i = await robot.get_pose()  # 实测位姿：恒等式按实际到达位置合成

        image_path = await self._capture()
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise HomographySessionError(f"无法读取图像: {image_path}")
        color = session.color
        # OpenCV 模式：仅档案策略（无档案回退默认）；VM 模式：保持纯默认阈值
        detections, profile_status = await self._detect_frame(image, color, session.waypoint)
        record = session.records[tier_index][local_index]
        record.image_filename = Path(image_path).name
        if detections:
            det = detections[0]
            anchor = session.anchor
            record.confirm(
                det,
                [
                    (anchor["x"] + base.x - pose_i.x) * 1000.0,
                    (anchor["y"] + base.y - pose_i.y) * 1000.0,
                ],
                color,
            )
        else:
            if profile_status == "calibrated":
                fail_reason = (
                    f"使用颜色档案未检测到{color}色块：档案可能已因光照变化失效，"
                    f"请到颜色标定页重采 {session.waypoint} 的{color}色样本"
                )
            else:
                fail_reason = (
                    f"未检测到{color}色块（无颜色档案，使用默认阈值），请确认色块在视野内；"
                    "到颜色标定页完成采样可提升检出率"
                )
            record.mark_skipped(fail_reason)
        if index is None:
            session.point_index = local_index + 1
            if session.point_index >= points_per_tier:
                session.point_index = 0
                session.tier_index = tier_index + 1
                if session.tier_index >= len(session.raises_m):
                    session.phase = "review"
        self._log(
            "camera_model_sweep",
            f"档 {tier_index + 1}/{len(session.raises_m)} 点 {local_index + 1}/{points_per_tier}: {record.status}"
            + (
                f" 像素=({record.pixel_xy[0]:.0f},{record.pixel_xy[1]:.0f})"
                f" 世界=({record.world_xy[0]:.1f},{record.world_xy[1]:.1f})mm"
                if record.status == "confirmed"
                else f"（{record.fail_reason}）"
            ),
        )
        return {
            "ok": True,
            "index": idx,
            "tier_index": tier_index,
            "status": record.status,
            "pixel_xy": record.pixel_xy,
            "world_xy": record.world_xy,
            "image_filename": record.image_filename,
            "detection": record.detection,
            "fail_reason": record.fail_reason,
            "color_profile": profile_status,
            "collected": session.tier_index * points_per_tier + session.point_index,
            "total": total,
            "phase": session.phase,
        }

    def exclude(self, index: int) -> dict:
        """复核环节剔除误识别点：状态置 skipped + excluded 标记（finish 只取 confirmed 点对）。"""
        session = self._require_session()
        if session.phase != "review":
            raise HomographySessionError("剔除仅复核（review）阶段可用")
        points_per_tier = session.shape.total_points
        if not 0 <= index < session.total_points:
            raise HomographySessionError(f"点序号越界: {index}")
        tier_index, local_index = divmod(index, points_per_tier)
        record = session.records[tier_index][local_index]
        if record.status != "confirmed":
            raise HomographySessionError(f"点 {index + 1} 非 confirmed，无需剔除")
        record.mark_excluded()
        self._log("camera_model_exclude", f"点 {index + 1}/{session.total_points} 已人工剔除")
        return {"ok": True, "index": index}

    async def finish(self) -> dict:
        """串行完成求解与发布，避免与取消交错。"""
        async with self._operation_lock:
            return await self._finish()

    async def _finish(self) -> dict:
        """求解模型 + 质量闸 + 直接发布（平面存档缺省，issue #649）。

        质量门：重投影/跨档一致性超阈值 → 阻断不入库（US7 自检）；confirmed
        占比低 → warning（可救场复核）。发布后会话即清（终态），槽底/台面由
        独立平面标定模块（plane_session）另行标定。
        """
        session = self._require_session()
        if session.phase != "review":
            raise HomographySessionError(f"当前阶段不允许 finish（phase={session.phase}）")
        tiers = self._collect_tiers()
        warnings: list[str] = []
        min_ratio = self._config.sweep_min_confirmed_ratio
        total_points = session.total_points
        confirmed_count = sum(len(tier.point_pairs) for tier in tiers)
        if confirmed_count < total_points * min_ratio:
            warnings.append(
                f"confirmed 点 {confirmed_count}/{total_points} 低于 {min_ratio:.0%}，"
                "覆盖率偏低，建议复核采集点（失败/剔除过多会拉低标定可信度）"
            )
        obs = self._waypoints.get(session.waypoint)
        reference_pose = replace(obs)
        image_size = await self._probe_image_size(tiers)
        focal = float(getattr(self._config, "camera_focal_px", 1108.5))
        # 标定求解是否解畸变（issue #670 期 1）：finish 活读 config（与 focal 同款）
        solve_distortion = bool(getattr(self._config, "camera_distortion_solve", True))
        try:
            model = await asyncio.to_thread(
                GlobalCameraModel.calibrate,
                list(tiers),
                reference_pose=reference_pose,
                anchor_touch_z=session.anchor["z"],
                focal_px=focal,
                image_size=image_size,
                solve_distortion=solve_distortion,
            )
        except Exception as exc:
            raise HomographySessionError(f"标定求解失败（点对可能退化/重复）: {exc}") from exc
        # 畸变可辨识性闸（issue #670 期 1，改善量判据）：解畸变相对零畸变的重投影
        # 改善须超过噪声才可信——现场 0.73→0.64 仅改善 0.09px < 噪声 0.64px 属噪声拟合
        # （覆盖内畸变效应不真实，外推致远槽引入 1~3mm 径向系统偏差）。离线双解成本
        # 可忽略；不可辨识 → 发布零畸变模型 model_z，distortion_gated=True 区分
        # 「被动收缩」与「主动关闭」（camera_distortion_solve=False）。
        distortion_gated = False
        if solve_distortion:
            model_d = model
            model_z = await asyncio.to_thread(
                GlobalCameraModel.calibrate,
                list(tiers),
                reference_pose=reference_pose,
                anchor_touch_z=session.anchor["z"],
                focal_px=focal,
                image_size=image_size,
                solve_distortion=False,
            )
            improvement_px = model_z.quality.reprojection_error_px - model_d.quality.reprojection_error_px
            noise_px = model_d.quality.reprojection_error_px
            if improvement_px <= noise_px * DISTORTION_IDENTIFIABILITY_MARGIN:
                model = model_z
                distortion_gated = True
                message = (
                    f"畸变拟合改善 {improvement_px:.2f}px ≤ 重投影噪声 {noise_px:.2f}px"
                    f"（零畸变 {model_z.quality.reprojection_error_px:.2f}px → 解畸变 "
                    f"{model_d.quality.reprojection_error_px:.2f}px），不可辨识"
                    "——已收缩为零畸变（铺满视野的大覆盖扫点可获得真实约束，issue #670）"
                )
                warnings.append(message)
                self._log("camera_model_distortion_gated", message)
        else:
            warnings.append("畸变求解已配置关闭，直接发布零畸变模型")
        # 数据自检闸（US7「不带病入库」）：重投影/跨档一致性超阈值 → 阻断发布，
        # 当场发现方块被碰/朝向漂移；confirmed 占比低仍走 warning（可救场复核）。
        # 阈值按图宽换算（issue #644），基准值 #639 复审起大幅放宽为名义保留
        # （只拦灾难性数据），依据见 QUALITY_GATE_PX 常量注释。
        # 对「最终发布模型」执行（可辨识性闸收缩后以零畸变模型指标过闸）。
        gate_px = QUALITY_GATE_PX * image_size[0] / GATE_REFERENCE_WIDTH_PX
        if model.quality.reprojection_error_px > gate_px:
            hint = ""
            if not solve_distortion:
                hint = "（畸变求解已配置关闭，若数据含明显畸变请开启 camera_distortion_solve 后重试）"
            raise HomographySessionError(
                f"结构模型重投影误差 {model.quality.reprojection_error_px:.2f}px 超阈值（{gate_px:.1f}px），"
                "扫点数据带病不入库——请复核误识别点/重扫" + hint
            )
        if model.quality.tier_consistency_px > gate_px:
            raise HomographySessionError(
                f"跨档一致性 {model.quality.tier_consistency_px:.2f}px 超阈值（{gate_px:.1f}px）"
                "（第三列不共线/前两列不重合），疑似扫点期间方块被碰或朝向漂移，不带病入库——请重扫"
            )
        # 覆盖度自检（issue #670 期 2，与期 1 闸互补——闸保不犯错，警告引导铺满）：
        # 入账户对像素到主点的最大半径低于 COVERAGE_WARN_RATIO × 图宽 → 远场
        # 单应/畸变外推无约束。只警告不阻断（数据本身可能仍合格）。
        coverage_px = max(
            math.hypot(u - model.principal_u, v - model.principal_v)
            for tier in tiers
            for (u, v), _ in tier.point_pairs
        )
        if coverage_px < COVERAGE_WARN_RATIO * image_size[0]:
            coverage_warning = (
                f"扫点覆盖半径仅 {coverage_px:.0f}px（图宽 {image_size[0]}），远场单应/畸变外推无约束"
                "——请加大网格行列或步长铺满视野（issue #670 期 2）"
            )
            warnings.append(coverage_warning)
            self._log("camera_model_coverage_warn", coverage_warning)
        stored = await asyncio.to_thread(
            self._store.publish, model, plane_archives=None, cup_eccentricity_xy=session.tip_eccentricity_xy
        )
        self._session = None
        self._motion = None
        self._jog_motion = None
        self._log(
            "camera_model_finish",
            f"模型求解完成并发布: {confirmed_count} 点，重投影 {model.quality.reprojection_error_px:.3f}px，"
            f"畸变 {np.round(model.distortion, 5).tolist()}，杯尖偏心 "
            + (
                f"({session.tip_eccentricity_xy[0] * 1000:+.2f},{session.tip_eccentricity_xy[1] * 1000:+.2f})mm"
                if session.tip_eccentricity_xy is not None
                else "未测量"
            )
            + "（平面存档缺省，待平面标定模块写入）",
        )
        for warning in warnings:
            self._log("camera_model_finish_warn", warning)
        return {
            "ok": True,
            "published": True,
            "fingerprint": stored.fingerprint,
            "reprojection_error_px": round(model.quality.reprojection_error_px, 3),
            "tier_consistency_px": round(model.quality.tier_consistency_px, 3),
            "distortion": [round(value, 6) for value in model.distortion],
            "point_count": confirmed_count,
            "warnings": warnings,
            "distortion_gated": distortion_gated,
        }

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不发布任何模型。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            waypoint = self._session.waypoint
            self._session = None
            self._motion = None
            self._jog_motion = None
            self._log("camera_model_cancel", f"标定已取消: {waypoint}")
            return {"ok": True, "active": False}

    # ─── 内部：采集与估计 ───

    def _collect_tiers(self) -> list[SweepTier]:
        session = self._require_session()
        tiers: list[SweepTier] = []
        obs = self._waypoints.get(session.waypoint)
        for tier_index, records in enumerate(session.records):
            pairs = [
                (tuple(record.pixel_xy), tuple(record.world_xy)) for record in records if record.status == "confirmed"
            ]
            if len(pairs) < _MIN_POINTS_PER_TIER:
                raise HomographySessionError(f"第 {tier_index + 1} 档确认点不足（{len(pairs)}/{_MIN_POINTS_PER_TIER}）")
            tiers.append(SweepTier(flange_z=obs.z + session.raises_m[tier_index], point_pairs=tuple(pairs)))
        return tiers

    async def _detect_frame(self, image, color: str, waypoint: str):
        """帧检测：共享原语（capture_utils），OpenCV 仅档案 / VM 纯默认阈值。"""
        return await detect_frame(self._detection, image, color, waypoint, vision_backend=self._config.vision_backend)

    async def _capture(self) -> str:
        """统一标定拍照：共享原语（capture_utils），错误转会话业务错误（REST 502）。"""
        try:
            return await capture_task_card(self._get_context)
        except CaptureError as exc:
            raise HomographySessionError(exc.detail, status_code=exc.status_code) from exc

    async def _probe_image_size(self, tiers: list[SweepTier]) -> tuple[int, int]:
        """从扫点证据图读取相机分辨率（图像是事实来源，不依赖配置抄写）。"""
        session = self._require_session()
        for records in session.records:
            for record in records:
                if record.status == "confirmed" and record.image_filename:
                    image_dir = Path(getattr(self._config, "image_dir", "./data/images"))
                    image = await asyncio.to_thread(cv2.imread, str(image_dir / record.image_filename))
                    if image is not None:
                        height, width = image.shape[:2]
                        return (int(width), int(height))
        raise HomographySessionError("无法读取扫点证据图确定相机分辨率")


__all__ = [
    "CameraCalibrationSession",
    "HomographySessionError",
    "HomographySweepService",
    "SweepRecord",
]
