"""平面标定会话服务（issue #649 模块 2；#660/#661 高度全触摸化）：盘面 + 台面触摸标定。

前置：模块 1（相机模型）已发布——会话启动时校验，未发布明确报「请先完成相机模型标定」。

高度只信触摸（issue #660/#661）：面积口径估高对掩码面积漂移灵敏（±1% 面积 ≈ ∓1.67mm，
印刷反锯齿渗色/光照日变化实锤把块高从 27.6 压到 26.3mm，真值约 30），全部退出指令 z
链路——块高 = anchor（模块 1 块顶触摸）− 盘面触摸，差分后吸盘压缩量两端相消。
**槽位印刷与托盘盘面同平面（用户现场纠正：槽没有深度）——「盘面触摸」即触托盘表面
任意空位**，无需对准槽位；触 1-3 点取中位（兼测盘面倾斜/单次误触）。

阶段 A（盘面）：前端明示「请撤走托盘上所有物块」。人工点动到盘面任意空位上方、
z 向下降轻触后「记录触摸」入账；拍照仍在（可选交叉校验：每帧检测全部六色槽印刷、
逐检测面积口径估 z 落日志，与触摸中位偏差 >3mm 出警告不阻断；一帧某色 ≥2 个检测 →
该色当帧不入账 + 警告，文案指向「托盘上可能残留物块」）。

阶段 B（台面）：提示把标定块挪到源区台面，块顶多触几点取中位；台面 = 块顶中位 − 块高；
sanity：台面 ≥ 盘面 − 3mm → 警告「台面高于盘面，标定块可能还在托盘上/未放到源区台面」，
不阻断；confirm_table → store.update_plane_archives 写入并热更新（沿 publish 既有
通知机制，指纹变化一次失效链触发一次）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.camera_model_store import CameraModelStore, PlaneArchives, StoredCameraModel
from embodied_agent.calibration.capture_utils import CaptureError, capture_task_card, detect_frame, estimate_touch_zs
from embodied_agent.calibration.grid_shapes import DEFAULT_SHAPE, GridShape, resolve_shape
from embodied_agent.config import AppConfig
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS
from embodied_agent.vision.colors import ZH_TO_EN, to_en, to_zh
from embodied_agent.vision.opencv.backend import ObservationPoseMismatchError, validate_observation_pose
from embodied_agent.vision.opencv.detection_service import DetectionService
from robot_protocol.pose import RobotPose, quaternion_angle_deg

# 阶段 A 每帧检测全部六色槽印刷（无排除）
SLOT_COLORS: tuple[str, ...] = tuple(ZH_TO_EN.values())
# 平移点动步长表（mm）：z 高度用户逐档控制，细步防撞（原复用垂直度尖点表，#648 尖点下线后本地化）
JOG_TRANSLATION_STEPS_MM = (0.5, 1.0, 2.0, 5.0, 10.0)
# 网格扫默认基础步长（复用既有 9 点标定配置口径，mm）
DEFAULT_GRID_STEP_MM = 40.0
# 槽底覆盖不足阈值（只警告不阻断）：槽数 / 总样本
MIN_SLOTS_FOR_COVERAGE = 4
MIN_SLOT_SAMPLES = 6
# 台面 sanity 余量（米）：台面 ≥ 盘面 − 3mm 即警告「标定块可能还在托盘上」
SANITY_TABLE_MARGIN_M = 0.003
# 触摸入账的最低下落量复用 anchor 校验口径（config.anchor_min_drop_m，默认 50mm）
# 面积估高交叉校验偏差上限（米）：视觉估高与触摸中位差超此即警告（不阻断）
CROSS_CHECK_TOLERANCE_M = 0.003


class PlaneCalibrationError(Exception):
    """平面标定会话业务错误：路由转换为 HTTPException（status_code + detail 保持 API 契约）。"""

    def __init__(self, detail: Any, status_code: int = 400, reason: str | None = None):
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code
        self.reason = reason


@dataclass
class PlaneCalibrationSession:
    """一次平面标定会话的全量状态。

    phase: slot=阶段 A 槽底 / table=阶段 B 台面。
    """

    color: str  # 标定块颜色（英文）
    grid_step_mm: float
    shape: GridShape
    stored: StoredCameraModel  # 模块 1 已发布模型的不可变快照（anchor_touch_z/reference_pose 取自这里）
    phase: str = "slot"
    slot_waypoint: str = TARGET_AREA_OBS  # 阶段 A 观察位（= 模块 1 标定观察位，按 reference_pose 反查，会话内一致）
    table_waypoint: str = SOURCE_AREA_OBS  # 阶段 B 观察位（源区台面）
    slot_touch_samples: list[float] = field(default_factory=list)  # 盘面触摸 z（米，issue #660 存档来源）
    table_touch_samples: list[float] = field(default_factory=list)  # 块顶触摸 z（米）
    slot_samples: dict[str, list[float]] = field(default_factory=dict)  # 槽身份(颜色) → 面积估高交叉校验样本
    slot_counts: dict[str, int] = field(default_factory=dict)  # 每槽入账帧数（前端计数表）
    slot_skipped: dict[str, int] = field(default_factory=dict)  # 每槽因同色多检跳过的帧数
    table_samples: list[float] = field(default_factory=list)  # 台面阶段块顶面积估高交叉校验样本
    warnings: list[str] = field(default_factory=list)
    grid_index: int = 0  # 网格扫游标
    grid_done: bool = False
    last_capture: dict | None = None  # 最近一帧入账明细（前端展示）
    # 计算结果
    slot_floor_touch_z: float | None = None
    block_height_m: float | None = None
    block_top_median: float | None = None
    table_touch_z: float | None = None

    def view(self) -> dict:
        return {
            "active": True,
            "phase": self.phase,
            "color": self.color,
            "grid_step_mm": self.grid_step_mm,
            "shape": self.shape.name,
            "slot_counts": dict(self.slot_counts),
            "slot_skipped": dict(self.slot_skipped),
            "slot_touch_count": len(self.slot_touch_samples),
            "table_touch_count": len(self.table_touch_samples),
            "table_sample_count": len(self.table_samples),
            "grid_index": self.grid_index,
            "grid_total": self.shape.total_points,
            "grid_done": self.grid_done,
            "warnings": list(self.warnings),
            "last_capture": self.last_capture,
            "slot_floor_touch_z": self.slot_floor_touch_z,
            "block_height_m": self.block_height_m,
            "table_touch_z": self.table_touch_z,
        }


class PlaneCalibrationService:
    """平面标定深模块；REST adapter 只做请求校验和错误转换（服务对象范式）。

    依赖经构造注入：robot、waypoints（源区观察位取值）、get_context（vision 拍照）、
    detection（色块检测）、config（vision_backend/面积先验）、motion（运动管理器）、
    logger（None 则静默）、camera_model_store（必填——issue #401 实例归一，发布后的
    热更新经 store 订阅机制驱动）。
    """

    def __init__(
        self,
        *,
        robot,
        waypoints,
        get_context: Callable | None = None,
        detection: DetectionService | None = None,
        config: AppConfig | None = None,
        motion=None,
        logger=None,
        camera_model_store: CameraModelStore,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._get_context = get_context
        self._detection = detection
        self._config = config
        self._motion_manager = motion
        self._motion = None  # HomographyMotion：网格扫移动
        self._jog_motion = None  # PlacementMotion：平移点动
        self._logger = logger
        self._store = camera_model_store
        self._session: PlaneCalibrationSession | None = None
        self._lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> PlaneCalibrationSession:
        if self._session is None:
            raise PlaneCalibrationError("未开始平面标定会话")
        return self._session

    async def _capture(self) -> str:
        """统一标定拍照（共享原语），错误转会话业务错误（REST 502）。"""
        try:
            return await capture_task_card(self._get_context)
        except CaptureError as exc:
            raise PlaneCalibrationError(exc.detail, status_code=exc.status_code) from exc

    async def _estimate_color(self, session: PlaneCalibrationSession, image_path: str, color: str, pose) -> list[float]:
        """一帧单色检测 → 逐检测估平面接触 z（面积口径 #639，共享原语 estimate_touch_zs）。

        档案查询用会话实际观察位（阶段 A=模块 1 标定观察位、阶段 B=源区台面），
        非默认观察位标定不落到错误 waypoint。单个方形先验不符（误识别）只跳过
        该检测，不拖垮整帧。
        """
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise PlaneCalibrationError(f"无法读取图像: {image_path}")
        waypoint = session.table_waypoint if session.phase == "table" else session.slot_waypoint
        detections, _ = await detect_frame(
            self._detection, image, color, waypoint, vision_backend=self._config.vision_backend
        )
        block_edge = float(getattr(self._config, "block_edge_mm", 30.0))
        zs = await estimate_touch_zs(session.stored.model, detections, pose, block_edge)
        return [z for z in zs if z is not None]

    def _grid_center(self, session: PlaneCalibrationSession) -> RobotPose:
        """网格中心：阶段 A = 模型标定基准（reference_pose，托盘观察位）；
        阶段 B = 源区观察位（朝向统一锁 reference_pose）。
        """
        ref = session.stored.model.reference_pose
        if session.phase == "slot":
            return replace(ref, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)
        source = self._waypoints.get(SOURCE_AREA_OBS)
        if source is None:
            raise PlaneCalibrationError("源区观察位未示教，请先在点位与校核页示教")
        return replace(source, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)

    def _find_observation_waypoint(self, target: RobotPose) -> str | None:
        """按位姿反查示教点位名（模块 1 标定观察位，供阶段 A 颜色档案查询用）。

        reference_pose 落盘时四元数被归一化，与示教原始位姿存在微小浮点差，故容差
        比较；非默认观察位标定时不落到默认 waypoint 的档案。
        """
        if not hasattr(self._waypoints, "list_all"):
            return None
        for name in self._waypoints.list_all():
            pose = self._waypoints.get(name)
            if pose is None:
                continue
            if self._pose_close(pose, target):
                return name
        return None

    @staticmethod
    def _pose_close(pose: RobotPose, target: RobotPose) -> bool:
        """位姿接近（1mm / 1° 容差）：reference_pose 与示教观察位同源比对。"""
        if max(abs(pose.x - target.x), abs(pose.y - target.y), abs(pose.z - target.z)) >= 1e-3:
            return False
        return quaternion_angle_deg(pose.quaternion, target.quaternion) < 1.0

    # ─── 会话 ───

    def session_view(self) -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。"""
        if self._session is None:
            return {"active": False}
        return self._session.view()

    async def start(
        self,
        *,
        color: str,
        grid_step_mm: float = DEFAULT_GRID_STEP_MM,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
    ) -> dict:
        """开始平面标定会话（不移动机器人）。

        前置校验：模块 1 相机模型已发布（store.load() 非 None），否则明确报
        「请先完成相机模型标定」——这是前置缺失，不是兜底。
        """
        async with self._lock:
            if self._session is not None and not force:
                raise PlaneCalibrationError(
                    {"message": "已有进行中的平面标定会话", "session": self.session_view()}, status_code=409
                )
            color_en = to_en(color)
            stored = await asyncio.to_thread(self._store.load)
            if stored is None:
                raise PlaneCalibrationError("请先完成相机模型标定（模块 1），再开始平面标定")
            try:
                shape = resolve_shape(shape_name)
            except LookupError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            if self._motion_manager is None:
                raise PlaneCalibrationError("运动管理器未注入", status_code=503)
            self._motion = await self._motion_manager.start_homography()
            self._jog_motion = await self._motion_manager.start_placement()
            # 阶段 A 观察位 = 模块 1 标定观察位（按 reference_pose 反查示教点位，
            # 非默认观察位标定不落到错误 waypoint 的颜色档案）
            slot_waypoint = self._find_observation_waypoint(stored.model.reference_pose) or TARGET_AREA_OBS
            self._session = PlaneCalibrationSession(
                color=color_en,
                grid_step_mm=grid_step_mm,
                shape=shape,
                stored=stored,
                slot_waypoint=slot_waypoint,
            )
            self._log(
                "plane_calibration_start",
                f"平面标定开始: {color_en}（阶段 A 槽底，请撤走托盘上所有物块；"
                f"网格 {shape.name} × {grid_step_mm:.0f}mm）",
            )
            return {"ok": True, "phase": "slot", "color": color_en, "grid_step_mm": grid_step_mm, "shape": shape.name}

    async def capture(self) -> dict:
        """原地手动拍一帧并入账（当前臂位姿，朝向闸校验）——面积估高仅作交叉校验。"""
        async with self._lock:
            return await self._capture_and_account()

    async def touch(self) -> dict:
        """记录一次触摸（阶段 A 盘面任意空位 / 阶段 B 标定块顶面）：GETPOSE z 入账。

        高度只信触摸（issue #660/#661）：面积估高对掩码面积漂移灵敏，已退出指令 z 链路。
        校验当前 z 比本阶段观察位至少低 anchor_min_drop_m（防把观察位高度当触摸，
        issue #190 同口径）。
        """
        async with self._lock:
            session = self._require_session()
            if session.phase not in ("slot", "table"):
                raise PlaneCalibrationError(f"当前阶段不允许触摸入账（phase={session.phase}）")
            pose = await self._robot.get_pose()
            waypoint = session.table_waypoint if session.phase == "table" else session.slot_waypoint
            obs = self._waypoints.get(waypoint)
            min_drop = self._config.anchor_min_drop_m
            if obs is not None and obs.z - pose.z < min_drop:
                target = "盘面" if session.phase == "slot" else "标定块顶面"
                raise PlaneCalibrationError(
                    f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                    f"请先点动下降轻触{target}（z 至少比观察位低 {min_drop * 1000:.0f}mm），再记录触摸"
                )
            samples = session.slot_touch_samples if session.phase == "slot" else session.table_touch_samples
            samples.append(pose.z)
            self._log(
                "plane_calibration_touch",
                f"触摸入账（阶段 {session.phase}）: z={pose.z * 1000:.1f}mm（第 {len(samples)} 点）",
            )
            return {
                "ok": True,
                "phase": session.phase,
                "touch_z": pose.z,
                "slot_touch_count": len(session.slot_touch_samples),
                "table_touch_count": len(session.table_touch_samples),
            }

    async def grid_sweep(self, index: int | None = None) -> dict:
        """自动网格扫一个点：移臂（以观察位为中心、朝向锁 reference_pose）→ 拍照 → 入账。

        index 为全局点序号；缺省按游标推进，扫完 shape 全部点后 grid_done=True
        （前端循环停止；更多帧可经 capture / jog + capture 补充）。
        """
        async with self._lock:
            session = self._require_session()
            if session.phase not in ("slot", "table"):
                raise PlaneCalibrationError(f"当前阶段不允许网格扫（phase={session.phase}）")
            center = self._grid_center(session)
            total = session.shape.total_points
            idx = index if index is not None else session.grid_index
            if index is None and session.grid_done:
                raise PlaneCalibrationError("本阶段网格已扫完，可用「拍照」或点动换位后补拍")
            if not 0 <= idx < total:
                raise PlaneCalibrationError(f"网格点序号越界: {idx}（共 {total} 点）")
            dx, dy = session.shape.offsets(session.grid_step_mm / 1000.0, session.grid_step_mm / 1000.0)[idx]
            ref = session.stored.model.reference_pose
            target = replace(center, x=center.x + dx, y=center.y + dy, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)
            await self._motion.move_sweep(target)
            session.grid_index = idx + 1
            session.grid_done = session.grid_index >= total
            result = await self._capture_and_account()
            result["index"] = idx
            result["grid_index"] = session.grid_index
            result["grid_total"] = total
            result["grid_done"] = session.grid_done
            return result

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict:
        """平移点动（仅 x/y/z，复用垂直度尖点平移步长表；旋转不提供，朝向锁死）。"""
        async with self._lock:
            session = self._require_session()
            if session.phase not in ("slot", "table"):
                raise PlaneCalibrationError(f"当前阶段不允许点动（phase={session.phase}）")
            if direction not in (-1, 1):
                raise PlaneCalibrationError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise PlaneCalibrationError("axis 必须为 x/y/z（平面标定点动仅平移）")
            if translation_step_mm not in JOG_TRANSLATION_STEPS_MM:
                raise PlaneCalibrationError("无效的平移步长")
            if self._jog_motion is None:
                raise PlaneCalibrationError("运动会话未建立", status_code=409)
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            self._log("plane_calibration_jog", f"点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm")
            return {"ok": True, "phase": session.phase}

    async def _capture_and_account(self) -> dict:
        """拍一帧并入账：朝向闸 → 拍照 → 逐色检测入账（阶段 A 全六色 / 阶段 B 只检标定色）。

        面积估高样本仅作交叉校验（issue #660 后不再是存档来源）；逐检测估高值逐帧落日志
        （观测缺口：漂移回溯需要帧级数值，不能只记计数）。
        """
        session = self._require_session()
        if session.phase not in ("slot", "table"):
            raise PlaneCalibrationError(f"当前阶段不允许拍摄（phase={session.phase}）")
        model = session.stored.model
        # 每次拍摄校验相机朝向（复用 backend 公开姿态守卫 validate_observation_pose，不重复实现）
        try:
            validate_observation_pose(model, await self._robot.get_pose())
        except ObservationPoseMismatchError as exc:
            raise PlaneCalibrationError(str(exc)) from exc
        image_path = await self._capture()
        pose = await self._robot.get_pose()
        detail: dict[str, dict] = {}
        z_detail: dict[str, list[float]] = {}
        if session.phase == "slot":
            for color in SLOT_COLORS:
                estimates = await self._estimate_color(session, image_path, color, pose)
                if len(estimates) >= 2:
                    # 同色多检：疑似托盘上残留物块 → 该色当帧不入账 + 警告（数据卫生，不阻断）
                    session.slot_skipped[color] = session.slot_skipped.get(color, 0) + 1
                    warning = (
                        f"一帧检出 {len(estimates)} 个{to_zh(color)}方块，疑似托盘上残留物块，本帧{to_zh(color)}不入账"
                    )
                    session.warnings.append(warning)
                    detail[color] = {"count": 0, "skipped_multi": len(estimates)}
                elif estimates:
                    session.slot_samples.setdefault(color, []).append(estimates[0])
                    session.slot_counts[color] = session.slot_counts.get(color, 0) + 1
                    detail[color] = {"count": 1, "skipped_multi": 0}
                    z_detail[to_zh(color)] = [round(estimates[0] * 1000.0, 1)]
                else:
                    detail[color] = {"count": 0, "skipped_multi": 0}
        else:
            estimates = await self._estimate_color(session, image_path, session.color, pose)
            session.table_samples.extend(estimates)
            detail[session.color] = {"count": len(estimates)}
            if estimates:
                z_detail[to_zh(session.color)] = [round(z * 1000.0, 1) for z in estimates]
        session.last_capture = {"image_filename": Path(image_path).name, "detail": detail}
        self._log(
            "plane_calibration_capture",
            f"拍摄入账（阶段 {session.phase}，交叉校验）: "
            + (
                f"槽样本 {dict(session.slot_counts)}，帧估高 {z_detail}"
                if session.phase == "slot"
                else f"块顶样本 {len(session.table_samples)}，帧估高 {z_detail}"
            ),
        )
        return {
            "ok": True,
            "phase": session.phase,
            "last_capture": session.last_capture,
            "slot_counts": dict(session.slot_counts),
            "slot_skipped": dict(session.slot_skipped),
            "table_sample_count": len(session.table_samples),
            "warnings": list(session.warnings),
        }

    async def confirm_slots(self) -> dict:
        """阶段 A 完成：盘面 = 触摸中位；块高 = anchor − 盘面（差分触摸链）；交叉校验只警告；进入阶段 B。"""
        async with self._lock:
            session = self._require_session()
            if session.phase != "slot":
                raise PlaneCalibrationError(f"当前阶段不允许确认盘面（phase={session.phase}）")
            if not session.slot_touch_samples:
                raise PlaneCalibrationError("还没有任何盘面触摸样本，请点动下降轻触盘面任意空位后「记录触摸」")
            slot_floor = float(np.median(session.slot_touch_samples))
            session.slot_floor_touch_z = slot_floor
            session.block_height_m = session.stored.model.anchor_touch_z - slot_floor
            # 面积估高交叉校验（只警告不阻断，issue #660）：视觉估高对渗色/光照漂移灵敏，
            # 与触摸中位偏差超限即提示——存档以触摸为准
            per_slot_medians = [float(np.median(values)) for values in session.slot_samples.values() if values]
            if per_slot_medians:
                covered = len(per_slot_medians)
                total_samples = sum(len(values) for values in session.slot_samples.values())
                if covered < MIN_SLOTS_FOR_COVERAGE:
                    session.warnings.append(
                        f"盘面视觉覆盖不足：仅 {covered}/6 槽有样本（交叉校验参考，不影响触摸存档）"
                    )
                if total_samples < MIN_SLOT_SAMPLES:
                    session.warnings.append(
                        f"盘面视觉样本不足：共 {total_samples} 个样本（交叉校验参考，不影响触摸存档）"
                    )
                vision_median = float(np.median(per_slot_medians))
                deviation_mm = (vision_median - slot_floor) * 1000.0
                self._log(
                    "plane_calibration_cross_check",
                    f"盘面交叉校验: 触摸 {slot_floor * 1000:.1f}mm vs 视觉估高 {vision_median * 1000:.1f}mm"
                    f"（偏差 {deviation_mm:+.1f}mm）",
                )
                if abs(deviation_mm) > CROSS_CHECK_TOLERANCE_M * 1000.0:
                    session.warnings.append(
                        f"视觉估高与触摸盘面偏差 {deviation_mm:+.1f}mm（限 ±{CROSS_CHECK_TOLERANCE_M * 1000:.0f}mm）"
                        "——存档以触摸为准；偏差大说明印刷渗色/光照漂移明显，视觉估高仅作参考"
                    )
            session.phase = "table"
            # 阶段切换重置网格游标（issue #652）：阶段 B 网格中心切到源区观察位，
            # 游标若不归零，阶段 B 网格扫会因游标越界而不可达
            session.grid_index = 0
            session.grid_done = False
            self._log(
                "plane_calibration_confirm_slots",
                f"盘面确认: {slot_floor:.4f}m（{len(session.slot_touch_samples)} 次触摸），"
                f"块高 {session.block_height_m * 1000:.1f}mm，进入阶段 B（把标定块挪到源区台面）",
            )
            return self.session_view()

    async def confirm_table(self) -> dict:
        """阶段 B 完成：台面 = 块顶触摸中位 − 块高；sanity/交叉校验警告不阻断；写入存档并热更新。"""
        async with self._lock:
            session = self._require_session()
            if session.phase != "table":
                raise PlaneCalibrationError(f"当前阶段不允许确认台面（phase={session.phase}）")
            if session.slot_floor_touch_z is None or session.block_height_m is None:
                raise PlaneCalibrationError("请先完成盘面确认（confirm_slots）")
            if not session.table_touch_samples:
                raise PlaneCalibrationError(
                    "还没有任何块顶触摸样本，请把标定块挪到源区台面、点动下降轻触块顶后「记录触摸」"
                )
            block_top = float(np.median(session.table_touch_samples))
            table_touch = block_top - session.block_height_m
            session.block_top_median = block_top
            session.table_touch_z = table_touch
            if table_touch >= session.slot_floor_touch_z - SANITY_TABLE_MARGIN_M:
                session.warnings.append(
                    f"台面 {table_touch * 1000:.1f}mm 高于盘面 −3mm（盘面 {session.slot_floor_touch_z * 1000:.1f}mm），"
                    "台面高于盘面，标定块可能还在托盘上/未放到源区台面"
                )
            if session.table_samples:
                vision_top = float(np.median(session.table_samples))
                deviation_mm = (vision_top - block_top) * 1000.0
                self._log(
                    "plane_calibration_cross_check",
                    f"块顶交叉校验: 触摸 {block_top * 1000:.1f}mm vs 视觉估高 {vision_top * 1000:.1f}mm"
                    f"（偏差 {deviation_mm:+.1f}mm）",
                )
                if abs(deviation_mm) > CROSS_CHECK_TOLERANCE_M * 1000.0:
                    session.warnings.append(
                        f"视觉估高与触摸块顶偏差 {deviation_mm:+.1f}mm（限 ±{CROSS_CHECK_TOLERANCE_M * 1000:.0f}mm）"
                        "——存档以触摸为准，视觉估高仅作参考"
                    )
            archives = PlaneArchives(
                slot_floor_touch_z=session.slot_floor_touch_z,
                table_touch_z=table_touch,
            )
            try:
                stored = await asyncio.to_thread(self._store.update_plane_archives, archives)
            except ValueError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            self._log(
                "plane_calibration_confirm_table",
                f"平面存档已发布: 盘面 {session.slot_floor_touch_z:.4f}m，台面 {table_touch:.4f}m"
                f"（已热更新，指纹 {stored.fingerprint[:8]}…）",
            )
            self._session = None
            self._motion = None
            self._jog_motion = None
            return {
                "ok": True,
                "published": True,
                "fingerprint": stored.fingerprint,
                "slot_floor_touch_z": session.slot_floor_touch_z,
                "table_touch_z": table_touch,
                "block_height_m": session.block_height_m,
                "warnings": session.warnings,
            }

    async def cancel(self) -> dict:
        """丢弃会话；不写入任何存档。"""
        async with self._lock:
            if self._session is None:
                return {"ok": True, "active": False}
            self._session = None
            self._motion = None
            self._jog_motion = None
            self._log("plane_calibration_cancel", "平面标定已取消")
            return {"ok": True, "active": False}


__all__ = [
    "DEFAULT_GRID_STEP_MM",
    "JOG_TRANSLATION_STEPS_MM",
    "MIN_SLOTS_FOR_COVERAGE",
    "MIN_SLOT_SAMPLES",
    "PlaneCalibrationError",
    "PlaneCalibrationService",
    "PlaneCalibrationSession",
    "SLOT_COLORS",
]
