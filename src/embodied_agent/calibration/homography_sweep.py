"""全局相机模型标定会话服务（issue #590；#649 收口为纯模型会话，槽底/台面拆到 plane_session）。

序列引擎形态（issue #672 期 3 PR-A）：流程 = 显式动作序列 ``HOMOGRAPHY_SEQUENCE``
（序列即数据），四个步骤对象实现统一四方法契约（``sequence.CalibrationStep`` 的
prepare / confirm / skip / view，无 run）：

1. anchor（必需）：吸盘抵住托盘槽内标定块顶面确认 → 块顶接触高度（触摸帧基准）；
2. tip（可选，issue #658，可跳过）：杯尖偏心双触测量——prepare 命令臂到 anchor 点
   上方、观察位 rz ±45° 的 ΔR 校正姿态，人工 z 向点动各触一次后 confirm 记录，
   双触齐即解算杯尖水平偏心 w（生产抓取就近对正后偏心随 rz 旋转，无 w 则抓取回退
   置零——缺省回退语义）；skip 直接进扫点；
3. sweep（必需，多点步）：多档高度（标准 / +5cm / +10cm，可配）各扫一遍网格——
   confirm 逐点推进（载荷 ``{"index": n}`` 可指定重扫），抬高档步距按距离比例放大，
   检测目标 = 标定块彩色顶面，点对合成沿用平移恒等式 world = F + (P_obs − P_i)；
4. review（必需）：复核——confirm 载荷带 ``{"index"}`` 为单点重扫、缺省即 finish
   求解模型（含畸变自标定，结构化 DLT + Nelder-Mead）→ 质量闸 → 直接发布相机模型
   （平面存档缺省，模块 2 plane_session 另行标定）。

步骤间传递中间结果的唯一通道是会话状态对象（``CameraCalibrationSession``）上的
显式字段（规范 §2.2 硬条款）；序列游标由 ``SequenceRunner`` 随会话持有（引擎不
发明持久化——重启丢会话，维持 #590 既有语义）。旁路操作（start / cancel / jog /
exclude）不进序列，留在 ``HomographySweepService``（#672 裁决 4）。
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
from embodied_agent.calibration.plane_session import is_valid_jog_step_mm
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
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

# 扫点覆盖度警告比例（issue #670 期 2）：入账户对像素到主点最大半径低于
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


def _require_robot(robot):
    """robot 未注入时统一 503（anchor/tip/sweep 都需要真实位姿 I/O）。"""
    if robot is None:
        raise HomographySessionError("机器人服务未注入", status_code=503)
    return robot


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
    """一次多高度标定会话的全量状态（序列步骤间显式传递的唯一通道，规范 §2.2）。

    步骤推进状态由 SequenceRunner 游标派生（view 的 ``phase`` 由服务注入，
    取值 = 当前步骤 id：anchor / tip / sweep / review，序列完成为 done）。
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
        """会话全量状态（前端切页恢复用；phase 由服务按序列游标注入）。"""
        return {
            "active": True,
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


# ─── 序列步骤（issue #672 期 3：流程 = 显式动作序列，删一步只改 HOMOGRAPHY_SEQUENCE）───


@dataclass(frozen=True)
class HomographyStepDeps:
    """homography 序列步骤共享依赖束（会话级：motion/scanner 随会话重建注入）。

    统一构造签名使 ``HOMOGRAPHY_SEQUENCE`` 可被逐类实例化（序列即数据）；
    步骤零会话状态——全部会话状态在 ``CameraCalibrationSession``（ctx）上。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询
    config: AppConfig  # 阈值/档位/焦距等
    store: CameraModelStore  # 全局相机模型存储（组合根唯一实例）
    motion: Any  # HomographyMotion（本会话扫点/就位移动）
    scanner: "SweepPointScanner"  # 单点扫描协作者（sweep 游标推进与 review 重扫共用）
    verticality_correction_provider: Callable[[], RigidCorrection | None] | None
    log: Callable[[str, str], None]  # (action, message) 日志回调


class HomographyStep(CalibrationStep):
    """homography 序列步骤基类：统一持依赖束（构造签名一致，序列可按类实例化）。"""

    def __init__(self, deps: HomographyStepDeps):
        self._deps = deps


class AnchorTouchStep(HomographyStep):
    """anchor 锚定对齐（必需）：GETPOSE 记录标定块世界坐标 F，臂自动归中回观察位。

    标定块全程不动，F 的 xy 复用于全部点对；F 的 z 即块顶接触高度（触摸帧
    平面基准，全场唯一一次触摸）。F 的 xy = GETPOSE 法兰位（issue #648：抓取 rz
    锁定到观察位 rz 后杯尖偏心为世界系常量，由 anchor 基准与放置学习天然吸收，
    尖点标定已下线，不再需要杯尖化补偿）。issue #190 校验链：臂必须先降到物块
    正上方——当前 z 比观察位 z 至少低 anchor_min_drop_m（默认 50mm），否则拒绝记录。
    anchor 超工作半径不过闸时本步不完成（游标不动），重示教后直接重试。
    """

    id = "anchor"
    label = "锚定对齐"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        deps = self._deps
        robot = _require_robot(deps.robot)
        pose = await robot.get_pose()
        obs = deps.waypoints.get(session.waypoint)
        min_drop = deps.config.anchor_min_drop_m
        if obs is not None and obs.z - pose.z < min_drop:
            deps.log(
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
        if obs is None:
            raise HomographySessionError(f"点位 {session.waypoint} 查询失败，请重新示教后重开会话")
        stored = await asyncio.to_thread(deps.store.load)
        effective = effective_camera_model(
            stored, distortion_apply=bool(getattr(deps.config, "camera_distortion_apply", True))
        )
        model = effective.model if effective is not None else None
        sweep_base = centered_capture_pose(
            model,
            obs,
            target_xy_m=(anchor_x, anchor_y),
            plane_touch_z_m=pose.z,
            camera_offset_xy_m=(deps.config.camera_to_suction_dx, deps.config.camera_to_suction_dy),
        )
        session.sweep_base_pose = sweep_base
        deps.log(
            "camera_model_centered",
            f"扫点基准归中（{'模型光轴' if model is not None else '机械偏移 fallback'}）: "
            f"观察位 → 归中位平移 ({(sweep_base.x - obs.x) * 1000:+.1f},{(sweep_base.y - obs.y) * 1000:+.1f})mm",
        )
        # 可达性硬闸（issue #632）：anchor 后全部参数已知，以归中位为基准逐点判定
        # 是否超出 AUBO-i5 工作半径——不过闸本步不完成（臂留在块顶），把标定块/
        # 观察位往基座方向挪动后直接重新 confirm 即可（会话不废）
        scale = float(getattr(deps.config, "camera_tier_step_scale", 0.0)) if deps.config else 0.0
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
            deps.log("camera_model_anchor_rejected", message)
            raise HomographySessionError(message)
        await deps.motion.return_to_base(sweep_base)
        deps.log(
            "camera_model_anchor",
            f"anchor 对齐: 标定块世界=({anchor_x * 1000:.1f},{anchor_y * 1000:.1f})mm，"
            f"块顶接触高度={pose.z:.4f}m（已回归中观察位）",
        )
        return {"ok": True, "done": True, "step": self.id, "anchor": session.anchor}

    def view(self, session: CameraCalibrationSession) -> dict:
        return {"jog_allowed": True, "skippable": self.skippable}


class CupTipDualTouchStep(HomographyStep):
    """杯尖偏心双触（可选，issue #658）：prepare 就位（side=pos/neg），confirm 记录触摸。

    prepare 命令臂到 anchor 点上方安全高度，姿态 = 观察位 rx/ry + rz 偏 ±45° 并经
    ΔR 校正（与生产抓取同姿态族，解出的偏心才能直接进抓取回退）；就位后人工 z 向
    点动下降接触标定块顶面再 confirm。双触齐即解算 w（done=True 自动推进）；守卫
    拒收则清空重触（本步不完成）。skip = 完成或跳过双触进扫点——未测量时下游以
    「偏心置零」缺省语义继续（规范 §2.2 硬条款 2 的可选步缺省回退）。
    """

    id = "tip"
    label = "杯尖双触"
    skippable = True

    @staticmethod
    def _side(payload: dict | None) -> str:
        side = (payload or {}).get("side")
        if side not in ("pos", "neg"):
            raise HomographySessionError("side 必须为 pos（+45°）或 neg（−45°）")
        return side

    async def prepare(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        deps = self._deps
        side = self._side(payload)
        _require_robot(deps.robot)
        obs = deps.waypoints.get(session.waypoint)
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
            deps.verticality_correction_provider() if deps.verticality_correction_provider is not None else None
        )
        if correction is not None:
            pose = apply_correction(pose, correction)
        await deps.motion.move_sweep(pose)
        deps.log(
            "camera_model_tip_prepare",
            f"杯尖双触就位（{'+45°' if side == 'pos' else '−45°'}）：已到 anchor 点上方 "
            f"{TIP_TOUCH_CLEARANCE_M * 1000:.0f}mm，请 z 向点动下降接触标定块顶面后确认",
        )
        return {"ok": True, "step": self.id, "side": side}

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        deps = self._deps
        side = self._side(payload)
        robot = _require_robot(deps.robot)
        pose = await robot.get_pose()
        anchor_z = session.anchor["z"]
        if abs(pose.z - anchor_z) > TIP_TOUCH_Z_WINDOW_M:
            raise HomographySessionError(
                f"未触到标定块顶面：当前 z={pose.z * 1000:.1f}mm 与 anchor 接触高度 "
                f"{anchor_z * 1000:.1f}mm 差 {abs(pose.z - anchor_z) * 1000:.1f}mm"
                f"（限 ±{TIP_TOUCH_Z_WINDOW_M * 1000:.0f}mm）——请 z 向点动到接触后再确认"
            )
        session.tip_touches[side] = pose
        deps.log(
            "camera_model_tip_touch",
            f"杯尖触摸记录（{'+45°' if side == 'pos' else '−45°'}）: "
            f"法兰=({pose.x * 1000:.1f},{pose.y * 1000:.1f},{pose.z * 1000:.1f})mm",
        )
        done = set(session.tip_touches) == {"pos", "neg"}
        if done:
            try:
                w = solve_cup_eccentricity(session.tip_touches["pos"], session.tip_touches["neg"])
            except CupEccentricityError as exc:
                session.tip_touches = {}
                deps.log("camera_model_tip_rejected", f"杯尖偏心解算拒收：{exc}")
                raise HomographySessionError(f"杯尖偏心解算拒收：{exc}——两次触摸已清空，请重新双触") from exc
            session.tip_eccentricity_xy = w
            deps.log(
                "camera_model_tip_solved",
                f"杯尖水平偏心解算: w=({w[0] * 1000:+.2f},{w[1] * 1000:+.2f})mm，"
                f"|w|={math.hypot(*w) * 1000:.2f}mm（随模型发布，进内容指纹）",
            )
        return {
            "ok": True,
            "done": done,
            "step": self.id,
            "side": side,
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": (
                None
                if session.tip_eccentricity_xy is None
                else [round(v * 1000.0, 3) for v in session.tip_eccentricity_xy]
            ),
        }

    async def skip(self, session: CameraCalibrationSession) -> dict:
        """完成或跳过双触（可选步）：未测量时下游以偏心置零的缺省语义继续。"""
        if session.tip_eccentricity_xy is None:
            self._deps.log(
                "camera_model_tip_skipped",
                "未测量杯尖偏心：抓取回退置零（吸盘明显偏心时抓取会带旋转性偏移，建议完成双触测量）",
            )
        return {
            "ok": True,
            "skipped": True,
            "step": self.id,
            "tip_eccentricity_xy": (
                None
                if session.tip_eccentricity_xy is None
                else [round(v * 1000.0, 3) for v in session.tip_eccentricity_xy]
            ),
        }

    def view(self, session: CameraCalibrationSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": (
                None
                if session.tip_eccentricity_xy is None
                else [round(v * 1000.0, 3) for v in session.tip_eccentricity_xy]
            ),
        }


class SweepPointScanner:
    """单点扫描协作者：SweepStep 游标推进与 ReviewFinishStep 复核重扫共用的单点实现。

    扫一个点：臂移到当前档网格位姿 → 拍照 → DetectionService 检测 → 合成点对。
    ``index`` 是全局点序号（档 × 档内序号）；缺省按会话游标顺序扫。游标推进只发生在
    ``index=None``（指定 index = 重扫该点，不动游标）；全部档扫完返回 ``done=True``。
    """

    def __init__(
        self,
        *,
        robot,
        motion,
        detection: DetectionService | None,
        config: AppConfig | None,
        get_context: Callable | None,
        log: Callable[[str, str], None],
    ):
        self._robot = robot
        self._motion = motion
        self._detection = detection
        self._config = config
        self._get_context = get_context
        self._log = log

    async def scan(self, session: CameraCalibrationSession, index: int | None = None) -> dict:
        robot = _require_robot(self._robot)
        points_per_tier = session.shape.total_points
        total = session.total_points
        idx = index if index is not None else session.tier_index * points_per_tier + session.point_index
        if not 0 <= idx < total:
            raise HomographySessionError(f"点序号越界: {idx}")
        tier_index, local_index = divmod(idx, points_per_tier)

        # 扫点基准 = anchor 归中观察位（issue #670 期 2；序列守卫保证 sweep 及之后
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
        detections, profile_status = await detect_frame(
            self._detection, image, color, session.waypoint, vision_backend=self._config.vision_backend
        )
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
        done = False
        if index is None:
            session.point_index = local_index + 1
            if session.point_index >= points_per_tier:
                session.point_index = 0
                session.tier_index = tier_index + 1
                if session.tier_index >= len(session.raises_m):
                    done = True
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
            "done": done,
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
        }

    async def _capture(self) -> str:
        """统一标定拍照：共享原语（capture_utils），错误转会话业务错误（REST 502）。"""
        try:
            return await capture_task_card(self._get_context)
        except CaptureError as exc:
            raise HomographySessionError(exc.detail, status_code=exc.status_code) from exc


class SweepStep(HomographyStep):
    """多档扫点（必需，多点步）：confirm 逐点推进，view 暴露计数。

    载荷 ``{"index": n}`` 指定重扫单点（不动游标）；缺省按游标顺序扫，全部档
    扫完（done=True）推进到 review。
    """

    id = "sweep"
    label = "多档扫点"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        index = (payload or {}).get("index")
        result = await self._deps.scanner.scan(session, index)
        result["step"] = self.id
        return result

    def view(self, session: CameraCalibrationSession) -> dict:
        return {
            "jog_allowed": False,
            "skippable": self.skippable,
            "collected": session.tier_index * session.shape.total_points + session.point_index,
            "total": session.total_points,
            "tier_index": session.tier_index,
            "tier_count": len(session.raises_m),
            "points_per_tier": session.shape.total_points,
        }


class ReviewFinishStep(HomographyStep):
    """复核与发布（必需）：confirm 载荷带 index 为单点重扫、缺省即 finish 求解发布。

    质量门：重投影/跨档一致性超阈值 → 阻断不入库（US7 自检）；confirmed 占比低 →
    warning（可救场复核）。发布后会话即清（终态，由服务 teardown），槽底/台面由
    独立平面标定模块（plane_session）另行标定。人工剔除走旁路 exclude 端点。
    """

    id = "review"
    label = "复核发布"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        index = (payload or {}).get("index")
        if index is not None:
            result = await self._deps.scanner.scan(session, int(index))
            result["step"] = self.id
            result["done"] = False  # 重扫不推进（复核仍待 finish 确认）
            return result
        return await self._finish(session)

    def view(self, session: CameraCalibrationSession) -> dict:
        records = [r for tier in session.records for r in tier]
        failed = sum(1 for r in records if r.status == "skipped" and not r.excluded)
        return {
            "jog_allowed": False,
            "skippable": self.skippable,
            "total": session.total_points,
            "confirmed_count": sum(1 for r in records if r.status == "confirmed"),
            "failed_count": failed,
            "has_failures": failed > 0,
        }

    async def _finish(self, session: CameraCalibrationSession) -> dict:
        deps = self._deps
        tiers = self._collect_tiers(session)
        warnings: list[str] = []
        min_ratio = deps.config.sweep_min_confirmed_ratio
        total_points = session.total_points
        confirmed_count = sum(len(tier.point_pairs) for tier in tiers)
        if confirmed_count < total_points * min_ratio:
            warnings.append(
                f"confirmed 点 {confirmed_count}/{total_points} 低于 {min_ratio:.0%}，"
                "覆盖率偏低，建议复核采集点（失败/剔除过多会拉低标定可信度）"
            )
        obs = deps.waypoints.get(session.waypoint)
        reference_pose = replace(obs)
        image_size = await self._probe_image_size(session)
        focal = float(getattr(deps.config, "camera_focal_px", 1108.5))
        # 标定求解是否解畸变（issue #670 期 1）：finish 活读 config（与 focal 同款）
        solve_distortion = bool(getattr(deps.config, "camera_distortion_solve", True))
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
                deps.log("camera_model_distortion_gated", message)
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
            math.hypot(u - model.principal_u, v - model.principal_v) for tier in tiers for (u, v), _ in tier.point_pairs
        )
        if coverage_px < COVERAGE_WARN_RATIO * image_size[0]:
            coverage_warning = (
                f"扫点覆盖半径仅 {coverage_px:.0f}px（图宽 {image_size[0]}），远场单应/畸变外推无约束"
                "——请加大网格行列或步长铺满视野（issue #670 期 2）"
            )
            warnings.append(coverage_warning)
            deps.log("camera_model_coverage_warn", coverage_warning)
        stored = await asyncio.to_thread(
            deps.store.publish, model, plane_archives=None, cup_eccentricity_xy=session.tip_eccentricity_xy
        )
        deps.log(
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
            deps.log("camera_model_finish_warn", warning)
        return {
            "ok": True,
            "done": True,
            "step": self.id,
            "published": True,
            "fingerprint": stored.fingerprint,
            "reprojection_error_px": round(model.quality.reprojection_error_px, 3),
            "tier_consistency_px": round(model.quality.tier_consistency_px, 3),
            "distortion": [round(value, 6) for value in model.distortion],
            "point_count": confirmed_count,
            "warnings": warnings,
            "distortion_gated": distortion_gated,
        }

    def _collect_tiers(self, session: CameraCalibrationSession) -> list[SweepTier]:
        tiers: list[SweepTier] = []
        obs = self._deps.waypoints.get(session.waypoint)
        for tier_index, records in enumerate(session.records):
            pairs = [
                (tuple(record.pixel_xy), tuple(record.world_xy)) for record in records if record.status == "confirmed"
            ]
            if len(pairs) < _MIN_POINTS_PER_TIER:
                raise HomographySessionError(f"第 {tier_index + 1} 档确认点不足（{len(pairs)}/{_MIN_POINTS_PER_TIER}）")
            tiers.append(SweepTier(flange_z=obs.z + session.raises_m[tier_index], point_pairs=tuple(pairs)))
        return tiers

    async def _probe_image_size(self, session: CameraCalibrationSession) -> tuple[int, int]:
        """从扫点证据图读取相机分辨率（图像是事实来源，不依赖配置抄写）。"""
        for records in session.records:
            for record in records:
                if record.status == "confirmed" and record.image_filename:
                    image_dir = Path(getattr(self._deps.config, "image_dir", "./data/images"))
                    image = await asyncio.to_thread(cv2.imread, str(image_dir / record.image_filename))
                    if image is not None:
                        height, width = image.shape[:2]
                        return (int(width), int(height))
        raise HomographySessionError("无法读取扫点证据图确定相机分辨率")


# 序列即数据（issue #672 期 3）：homography 流程的唯一声明——删/换一步只改本元组，
# 其余步骤零改动（「删除归中」式抽检锚点：去掉 CupTipDualTouchStep 后其余照常）。
HOMOGRAPHY_SEQUENCE: tuple[type[HomographyStep], ...] = (
    AnchorTouchStep,
    CupTipDualTouchStep,
    SweepStep,
    ReviewFinishStep,
)


class HomographySweepService:
    """多高度标定会话服务（序列引擎形态，issue #672 期 3）：持会话状态与序列游标。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``HOMOGRAPHY_SEQUENCE`` 实例化步骤；序列推进经 ``prepare_step`` / ``confirm_step``
    / ``skip_step``（旧 anchor/tip_*/sweep/finish 相位端点已删，#672 裁决 2 无兼容期）。
    旁路操作（start/cancel/status/jog/exclude）不进序列，留在本服务（裁决 4）。
    ``phase`` 字段语义由游标派生（= 当前步骤 id，序列完成为 done），保持返回 dict
    中前端所需字段语义连续。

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
        self._runner: SequenceRunner | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> CameraCalibrationSession:
        if self._session is None:
            raise HomographySessionError("未开始标定会话")
        return self._session

    def _tier_raises(self) -> tuple[float, ...]:
        raw = getattr(self._config, "camera_tier_raises_m", "0.0,0.05,0.10") if self._config else "0.0,0.05,0.10"
        try:
            return parse_tier_raises(raw)
        except ValueError as exc:
            raise HomographySessionError(str(exc)) from exc

    def _current_step_id(self) -> str | None:
        """当前步骤 id（会话存活期间 runner 与会话同建同清）。"""
        if self._runner is None:
            return None
        return self._runner.current_id

    def _build_sequence(self) -> tuple[HomographyStep, ...]:
        """按 HOMOGRAPHY_SEQUENCE 实例化本会话步骤（会话级依赖 motion 随会话注入）。"""
        deps = HomographyStepDeps(
            robot=self._robot,
            waypoints=self._waypoints,
            config=self._config,
            store=self._store,
            motion=self._motion,
            scanner=SweepPointScanner(
                robot=self._robot,
                motion=self._motion,
                detection=self._detection,
                config=self._config,
                get_context=self._get_context,
                log=self._log,
            ),
            verticality_correction_provider=self._verticality_correction_provider,
            log=self._log,
        )
        return tuple(step_cls(deps) for step_cls in HOMOGRAPHY_SEQUENCE)

    def _aggregate_view(
        self, session: CameraCalibrationSession, result: dict | None = None
    ) -> dict:
        """聚合游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。

        result 为 None 时基于 ``session.view()`` 新建；否则原地补齐并返回。
        """
        if result is None:
            result = session.view()
        result["phase"] = self._current_step_id() or "done"
        aggregate = self._runner.view(session)
        result["sequence"] = aggregate["sequence"]
        result["current"] = aggregate["current"]
        result["view"] = aggregate["view"]
        return result

    def _decorate(self, result: dict) -> dict:
        """补游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。"""
        return self._aggregate_view(self._session, result)

    def _teardown(self) -> None:
        """清会话（含序列游标）与运动引用——序列完成（finish 发布）/ cancel 共用。"""
        self._session = None
        self._runner = None
        self._motion = None
        self._jog_motion = None

    # ─── 会话 ───

    def session_view(self) -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。

        含序列聚合（sequence/current/view，#672 期 3）与游标派生 phase。
        """
        if self._session is None:
            return {"active": False}
        return self._aggregate_view(self._session)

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
        self._runner = SequenceRunner(self._build_sequence())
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

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict:
        """当前步骤就位（如 tip 双触的 side 就位）；不推进游标。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.prepare_step(session, step_id, payload)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            return result

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict:
        """确认推进（多点步逐次推进）；序列完成（finish 发布）时清会话。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.confirm_step(session, step_id, payload)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    async def skip_step(self, step_id: str) -> dict:
        """跳过当前可选步骤（必需步骤拒绝）；推进游标。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.skip_step(session, step_id)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    # ─── 旁路操作（#672 裁决 4：不进序列）───

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict:
        """会话内平移点动（issue #668）：仅 anchor/tip 步骤放行。

        sweep/review 步骤的网格点位由基准位姿推算，手动移位会破坏点对恒等式
        （world = F + (P_obs − P_i)）——拒绝并明确提示「扫点期间禁止点动」；
        z 向下降即满足 anchor 预备、tip 双触的触摸就位（#658 不再只能 skip）。
        运动走 PlacementMotion.jog_translation（与会话 `_motion`（HomographyMotion
        扫点移动）分离，照 plane_service.jog 同路径）；仅平移（axis x/y/z），
        步长须在步长表首尾闭区间内（issue #667 期 4b 统一面板滑块自由值可过，
        超上限拒绝）；返回当前位姿供前端回显。
        """
        async with self._operation_lock:
            self._require_session()
            if self._current_step_id() not in ("anchor", "tip"):
                raise HomographySessionError(
                    "扫点期间禁止点动：sweep/review 相位网格点位由基准位姿推算，手动移位会破坏点对恒等式"
                )
            if direction not in (-1, 1):
                raise HomographySessionError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise HomographySessionError("axis 必须为 x/y/z（会话内点动仅平移）")
            if not is_valid_jog_step_mm(translation_step_mm):
                raise HomographySessionError("无效的平移步长")
            if self._jog_motion is None:
                raise HomographySessionError("运动会话未建立", status_code=409)
            robot = _require_robot(self._robot)
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            pose = await robot.get_pose()  # 当前位姿（GETPOSE）供前端回显
            self._log(
                "camera_model_jog",
                f"会话内点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm（phase={self._current_step_id()}）",
            )
            return {
                "ok": True,
                "phase": self._current_step_id() or "done",
                "pose": {"x": pose.x, "y": pose.y, "z": pose.z},
            }

    def exclude(self, index: int) -> dict:
        """复核环节剔除误识别点（旁路，review 步骤可用）：置 skipped + excluded 标记。"""
        session = self._require_session()
        if self._current_step_id() != "review":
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

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不发布任何模型。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            waypoint = self._session.waypoint
            self._teardown()
            self._log("camera_model_cancel", f"标定已取消: {waypoint}")
            return {"ok": True, "active": False}


__all__ = [
    "AnchorTouchStep",
    "CameraCalibrationSession",
    "CupTipDualTouchStep",
    "HOMOGRAPHY_SEQUENCE",
    "HomographySessionError",
    "HomographyStep",
    "HomographyStepDeps",
    "HomographySweepService",
    "ReviewFinishStep",
    "SweepPointScanner",
    "SweepRecord",
    "SweepStep",
]
