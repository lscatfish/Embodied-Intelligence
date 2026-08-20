"""多高度全局相机模型标定会话服务（issue #590，重写自单层九点扫点会话）。

一次会话产出全局相机模型与平面存档，全场唯一一次触摸：

1. anchor：吸盘抵住托盘槽内标定块顶面确认 → 块顶接触高度（触摸帧基准）；
2. sweep：多档高度（标准 / +5cm / +10cm，可配）各扫一遍网格——抬高档步距按
   距离比例放大（方块轨迹铺满画面，畸变信号集中在边缘）；检测目标 = 标定块
   彩色顶面；点对合成沿用平移恒等式 world = F + (P_obs − P_i)；
3. review：人工剔除误识别点；
4. finish：求解模型（含畸变自标定，结构化 DLT + Nelder-Mead）→ 回观察位拍
   六槽同框 → 槽底接触高度（多槽联合估计，标定块占着的槽自然缺席）→
   标定块高度 = 块顶 − 槽底 → 进入 table 阶段；
5. table：操作员把标定块挪到源区台面 → 臂到源区观察位拍一张 → 块顶接触高度
   （照片估高）→ 台面 = 块顶 − 标定块高度 → 发布模型 + 平面存档（写入即通知）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.camera_model_store import CameraModelStore, PlaneArchives
from embodied_agent.calibration.grid_shapes import DEFAULT_SHAPE, GridShape, resolve_shape
from embodied_agent.calibration.sweep_reachability import (
    ESTIMATED_ANCHOR_DROP_M,
    describe_gate_failure,
    find_unreachable,
    max_grid_step_mm,
    parse_tier_raises,
    tier_step_m,
)
from embodied_agent.calibration.tool_tip import tip_offset_world
from embodied_agent.config import AppConfig
from embodied_agent.vision.colors import ZH_TO_EN
from embodied_agent.vision.opencv.camera_model import GlobalCameraModel, SweepTier
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy

# 每档最少确认点数（结构化 DLT 需要跨档共享约束；与模型的下限一致）
_MIN_POINTS_PER_TIER = 6
# 槽底联合估计最少检出槽数（刚性板共面，多槽平均压噪声）
_MIN_SLOT_OBSERVATIONS = 2
# finish 质量闸阈值（px）：在参考宽度下标定，按实际图宽等比换算（issue #644——
# #641 分辨率 1280→3072 后同一物理误差像素数 ×2.4，旧绝对阈值误拦合格数据）。
# #639 复审裁决：阈值大幅放宽到名义保留——跨档一致性指标对量化噪声敏感
# （实测上限 7px），1.0px 定标于 1280 时代、无物理依据，闸只拦灾难性数据；
# 保留闸结构而非删除，方便日后定标回收（10.0px@1280 ≈ 3072 下 24px）。
QUALITY_GATE_PX = 10.0
GATE_REFERENCE_WIDTH_PX = 1280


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

    phase: anchor=待对齐确认 / sweep=扫点中 / review=待复核 /
    table_wait=待操作员把标定块挪到源区台面。
    """

    waypoint: str
    table_waypoint: str
    color: str
    grid_step_mm: float
    raises_m: tuple[float, ...]
    shape: GridShape
    anchor: dict | None = None  # anchor 对齐时法兰位姿 F {"x","y","z"}（米）
    tier_index: int = 0  # 当前档序号
    point_index: int = 0  # 档内游标：下一个待扫点序号
    records: list[list[SweepRecord]] = field(default_factory=list)
    phase: str = "anchor"
    model: GlobalCameraModel | None = None
    slot_floor_touch_z: float | None = None
    block_height_m: float | None = None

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
        """当前档步长：基础步长 × 放大倍率（保持画面覆盖）——公式单点实现于
        sweep_reachability.tier_step_m（与可达性判定共用，issue #632）。

        scale=0（默认配置）按几何距离比自动放大（抬高档距锚点更远、相似三角形）；
        scale>0 为固定倍率覆盖（US23 物理常数进配置）。
        """
        anchor_z = self.anchor["z"] if self.anchor else obs_z - ESTIMATED_ANCHOR_DROP_M
        return tier_step_m(
            self.grid_step_mm,
            obs_z,
            anchor_z,
            self.raises_m,
            self.tier_index,
            scale=scale,
        )

    def view(self) -> dict:
        """会话全量状态（前端切页恢复用）。"""
        return {
            "active": True,
            "phase": self.phase,
            "waypoint": self.waypoint,
            "table_waypoint": self.table_waypoint,
            "color": self.color,
            "grid_step_mm": self.grid_step_mm,
            "raises_m": list(self.raises_m),
            "shape": self.shape.name,
            "anchor": self.anchor,
            "tier_index": self.tier_index,
            "point_index": self.point_index,
            "points_per_tier": self.shape.total_points,
            "total_points": self.total_points,
            "records": [r.to_dict() for tier_records in self.records for r in tier_records],
            "model_solved": self.model is not None,
            "slot_floor_touch_z": self.slot_floor_touch_z,
            "block_height_m": self.block_height_m,
        }


class HomographySweepService:
    """多高度标定会话服务：编排锚定/多档扫点/槽底帧/台面帧/求解发布（单会话语义）。

    依赖经构造注入：robot（None 时 anchor/sweep 报 503）、waypoints（点位示教查询 +
    观察位取值）、get_context（取 vision 的拍照能力）、detection（色块检测）、
    config（vision_backend 决定检测策略/焦距/档位）、logger（None 则静默）、
    camera_model_store（必填——issue #401 实例归一：生产始终注入组合根唯一实例，
    发布后的热更新经 store 订阅机制驱动）、tool_tip_reader（anchor 杯尖补偿）。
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
        tool_tip_reader: Callable | None = None,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._get_context = get_context
        self._detection = detection
        self._config = config
        self._motion_manager = motion
        self._motion = None
        self._logger = logger
        self._tool_tip_reader = tool_tip_reader
        self._store = camera_model_store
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
        table_waypoint: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
    ) -> dict:
        """串行创建会话，避免与在途取消或扫点交错。"""
        async with self._operation_lock:
            return await self._start(
                waypoint=waypoint,
                table_waypoint=table_waypoint,
                color=color,
                grid_step_mm=grid_step_mm,
                force=force,
                shape_name=shape_name,
            )

    async def _start(
        self,
        *,
        waypoint: str,
        table_waypoint: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
    ) -> dict:
        """开始标定会话。不移动机器人——用户已用示教器把吸盘对准槽内标定块（anchor 预备位）。

        已有进行中会话时抛 409（前端弹确认后以 force=true 重试）。
        """
        if self._session is not None and not force:
            raise HomographySessionError(
                {"message": "已有进行中的标定会话", "session": self.session_view()}, status_code=409
            )
        if self._waypoints.get(waypoint) is None:
            raise HomographySessionError(f"点位 {waypoint} 未示教，请先在点位与校核页示教")
        if self._waypoints.get(table_waypoint) is None:
            raise HomographySessionError(f"台面点位 {table_waypoint} 未示教，请先在点位与校核页示教")
        try:
            shape = resolve_shape(shape_name)
        except LookupError as exc:
            raise HomographySessionError(str(exc)) from exc
        raises = self._tier_raises()
        self._session = CameraCalibrationSession(
            waypoint=waypoint,
            table_waypoint=table_waypoint,
            color=color,
            grid_step_mm=grid_step_mm,
            raises_m=raises,
            shape=shape,
        )
        if self._motion_manager is None:
            self._session = None
            raise HomographySessionError("运动管理器未注入", status_code=503)
        self._motion = await self._motion_manager.start_homography()
        self._log(
            "camera_model_start",
            f"多高度标定开始: {waypoint}（{color}，{len(raises)} 档 × {shape.total_points} 点，"
            f"步长 {grid_step_mm:.0f}mm，台面档位 {table_waypoint}，待 anchor 对齐）",
        )
        return {
            "ok": True,
            "phase": "anchor",
            "waypoint": waypoint,
            "table_waypoint": table_waypoint,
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
        平面基准，全场唯一一次触摸）。F 的 xy 语义（issue #291）：用户以杯尖对尖，
        GETPOSE 记的是法兰位姿——有工具尖点 t̄ 时按锚点真实姿态补偿为杯尖（物块
        中心）XY，否则为法兰 XY。issue #190 校验链：臂必须先降到物块正上方——当前
        z 比观察位 z 至少低 anchor_min_drop_m（默认 50mm），否则拒绝记录。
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
        tip_offset = None
        tool_tip = self._tool_tip_reader() if self._tool_tip_reader is not None else None
        if tool_tip is not None:
            tip_offset = tip_offset_world(pose.quaternion, tool_tip)
            anchor_x += tip_offset[0]
            anchor_y += tip_offset[1]
        session.anchor = {"x": anchor_x, "y": anchor_y, "z": pose.z}
        # 可达性硬闸（issue #632）：anchor 后全部参数已知，扫点前逐点判定是否超出
        # AUBO-i5 工作半径——不过闸 phase 保持 anchor、臂留在块顶，重示教观察位后
        # 直接重新 anchor 即可（会话不废，无需取消重来）
        if obs is not None:
            scale = float(getattr(self._config, "camera_tier_step_scale", 0.0)) if self._config else 0.0
            violations = find_unreachable(
                obs,
                pose.z,
                grid_step_mm=session.grid_step_mm,
                raises_m=session.raises_m,
                shape=session.shape,
                scale=scale,
            )
            if violations:
                max_step = max_grid_step_mm(
                    obs,
                    pose.z,
                    raises_m=session.raises_m,
                    shape=session.shape,
                    scale=scale,
                )
                message = describe_gate_failure(
                    violations,
                    waypoint=session.waypoint,
                    grid_step_mm=session.grid_step_mm,
                    max_step_mm=max_step,
                )
                self._log("camera_model_anchor_rejected", message)
                raise HomographySessionError(message)
        await self._motion.return_to_observation(session.waypoint)
        session.phase = "sweep"
        tip_note = (
            f"，杯尖补偿 {tip_offset[0] * 1000.0:+.1f},{tip_offset[1] * 1000.0:+.1f}mm"
            if tip_offset is not None
            else ""
        )
        self._log(
            "camera_model_anchor",
            f"anchor 对齐: 标定块世界=({anchor_x * 1000:.1f},{anchor_y * 1000:.1f})mm，"
            f"块顶接触高度={pose.z:.4f}m{tip_note}（已回观察位）",
        )
        return {"ok": True, "phase": "sweep", "anchor": session.anchor}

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
        robot = self._require_robot()
        points_per_tier = session.shape.total_points
        total = session.total_points
        idx = index if index is not None else session.tier_index * points_per_tier + session.point_index
        if index is None and session.phase == "review":
            raise HomographySessionError(f"{total} 点已扫完，请复核后 finish（或指定 index 重扫）")
        if not 0 <= idx < total:
            raise HomographySessionError(f"点序号越界: {idx}")
        tier_index, local_index = divmod(idx, points_per_tier)

        obs = self._waypoints.get(session.waypoint)
        session.tier_index = tier_index
        tier_z = obs.z + session.raises_m[tier_index]
        step_m = session.tier_step_m(obs.z, scale=float(getattr(self._config, "camera_tier_step_scale", 0.0)))
        dx, dy = session.shape.offsets(step_m)[local_index]
        await self._motion.move_sweep(replace(obs, x=obs.x + dx, y=obs.y + dy, z=tier_z))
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
                    (anchor["x"] + obs.x - pose_i.x) * 1000.0,
                    (anchor["y"] + obs.y - pose_i.y) * 1000.0,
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
        """串行完成求解与槽底帧，避免与取消交错。"""
        async with self._operation_lock:
            return await self._finish()

    async def _finish(self) -> dict:
        """求解模型 + 拍槽底帧：跨档结构化 DLT（含畸变自标定）→ 槽底联合估计 → 块高。

        完成后会话进入 table_wait——操作员把标定块挪到源区台面后调 table() 发布。
        质量门：重投影/跨档一致性超阈值 → 阻断不入库（US7 自检）；confirmed 占比低 → warning（可救场复核）。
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
        try:
            model = await asyncio.to_thread(
                GlobalCameraModel.calibrate,
                list(tiers),
                reference_pose=reference_pose,
                anchor_touch_z=session.anchor["z"],
                focal_px=focal,
                image_size=image_size,
            )
        except Exception as exc:
            raise HomographySessionError(f"标定求解失败（点对可能退化/重复）: {exc}") from exc
        # 数据自检闸（US7「不带病入库」）：重投影/跨档一致性超阈值 → 阻断发布，
        # 当场发现方块被碰/朝向漂移；confirmed 占比低仍走 warning（可救场复核）。
        # 阈值按图宽换算（issue #644），基准值 #639 复审起大幅放宽为名义保留
        # （只拦灾难性数据），依据见 QUALITY_GATE_PX 常量注释。
        gate_px = QUALITY_GATE_PX * image_size[0] / GATE_REFERENCE_WIDTH_PX
        if model.quality.reprojection_error_px > gate_px:
            raise HomographySessionError(
                f"结构模型重投影误差 {model.quality.reprojection_error_px:.2f}px 超阈值（{gate_px:.1f}px），"
                "扫点数据带病不入库——请复核误识别点/重扫"
            )
        if model.quality.tier_consistency_px > gate_px:
            raise HomographySessionError(
                f"跨档一致性 {model.quality.tier_consistency_px:.2f}px 超阈值（{gate_px:.1f}px）"
                "（第三列不共线/前两列不重合），疑似扫点期间方块被碰或朝向漂移，不带病入库——请重扫"
            )
        session.model = model

        # 槽底帧：回观察位拍一张，非标定色的全部槽印刷联合估计槽底接触高度
        await self._motion.return_to_observation(session.waypoint)
        pose = await self._robot.get_pose()
        image_path = await self._capture()
        slot_colors = [color for color in ZH_TO_EN.values() if color != session.color]
        plane_estimates = await self._estimate_plane_from_frame(model, image_path, slot_colors, session.waypoint, pose)
        if len(plane_estimates) < _MIN_SLOT_OBSERVATIONS:
            raise HomographySessionError(
                f"槽底联合估计检出不足（{len(plane_estimates)}/{_MIN_SLOT_OBSERVATIONS}），"
                "请确认托盘在视野内后重试 finish"
            )
        slot_floor = float(np.mean(plane_estimates))
        session.slot_floor_touch_z = slot_floor
        session.block_height_m = session.anchor["z"] - slot_floor
        if session.block_height_m <= 0.005 or session.block_height_m > 0.2:
            warnings.append(
                f"标定块高度 {session.block_height_m * 1000:.1f}mm 反常（块顶接触高度 − 槽底），请复核 anchor 与槽底帧"
            )
        session.phase = "table_wait"
        self._log(
            "camera_model_finish",
            f"模型求解完成: {confirmed_count} 点，重投影 {model.quality.reprojection_error_px:.3f}px，"
            f"畸变 {np.round(model.distortion, 5).tolist()}；槽底接触高度 {slot_floor:.4f}m"
            f"（{len(plane_estimates)} 槽联合），块高 {session.block_height_m * 1000:.1f}mm；"
            "待把标定块挪到源区台面后执行 table",
        )
        for warning in warnings:
            self._log("camera_model_finish_warn", warning)
        return {
            "ok": True,
            "phase": "table_wait",
            "reprojection_error_px": round(model.quality.reprojection_error_px, 3),
            "tier_consistency_px": round(model.quality.tier_consistency_px, 3),
            "distortion": [round(value, 6) for value in model.distortion],
            "point_count": confirmed_count,
            "slot_observations": len(plane_estimates),
            "slot_floor_touch_z": slot_floor,
            "block_height_m": session.block_height_m,
            "warnings": warnings,
        }

    async def table(self) -> dict:
        """台面帧：标定块已挪到源区台面 → 源区观察位拍照估块顶 → 台面 = 块顶 − 块高 → 发布。"""
        async with self._operation_lock:
            session = self._require_session()
            if session.phase != "table_wait" or session.model is None:
                raise HomographySessionError(f"当前阶段不允许 table（phase={session.phase}）")
            await self._motion.return_to_observation(session.table_waypoint)
            pose = await self._robot.get_pose()
            image_path = await self._capture()
            estimates = await self._estimate_plane_from_frame(
                session.model, image_path, [session.color], session.table_waypoint, pose
            )
            if not estimates:
                raise HomographySessionError(f"源区未检出{session.color}标定块，请确认已把标定块挪到源区台面后重试")
            table_touch = float(estimates[0]) - session.block_height_m
            plane_archives = PlaneArchives(
                slot_floor_touch_z=session.slot_floor_touch_z,
                table_touch_z=table_touch,
            )
            stored = await asyncio.to_thread(self._store.publish, session.model, plane_archives=plane_archives)
            summary = {
                "ok": True,
                "published": True,
                "fingerprint": stored.fingerprint,
                "slot_floor_touch_z": plane_archives.slot_floor_touch_z,
                "table_touch_z": plane_archives.table_touch_z,
                "block_height_m": session.block_height_m,
                "reprojection_error_px": round(session.model.quality.reprojection_error_px, 3),
            }
            self._log(
                "camera_model_publish",
                f"全局相机模型已发布: 槽底 {plane_archives.slot_floor_touch_z:.4f}m，"
                f"台面 {table_touch:.4f}m（已热更新，指纹 {stored.fingerprint[:8]}…）",
            )
            self._session = None
            self._motion = None
            return summary

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不发布任何模型。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            waypoint = self._session.waypoint
            self._session = None
            self._motion = None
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
        """帧检测：OpenCV 模式仅档案策略（无档案回退默认）；VM 模式纯默认阈值。"""
        policy = (
            SearchPolicy.PROFILE_THEN_DEFAULT if self._config.vision_backend == "opencv" else SearchPolicy.DEFAULT_ONLY
        )
        return await asyncio.to_thread(self._detection.detect, image, color, waypoint, policy=policy)

    async def _capture(self) -> str:
        ctx = self._get_context()
        try:
            image_path = await ctx.vision.capture_task_card()
        except Exception as exc:
            raise HomographySessionError(f"CAPTURE 失败: {exc}", status_code=502) from exc
        if not image_path:
            raise HomographySessionError("拍照后未等到新图片，请检查冒烟服务或 VM 连接")
        return image_path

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

    async def _estimate_plane_from_frame(
        self,
        model: GlobalCameraModel,
        image_path: str,
        colors: list[str],
        waypoint: str,
        pose,
    ) -> list[float]:
        """一帧多色检测，按掩码像素面积对每个 30mm 方形估其所在平面接触高度（#639 面积口径）。"""
        block_edge = float(getattr(self._config, "block_edge_mm", 30.0))
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise HomographySessionError(f"无法读取图像: {image_path}")
        estimates: list[float] = []
        for color in colors:
            detections, _ = await self._detect_frame(image, color, waypoint)
            for det in detections:
                try:
                    estimates.append(
                        await asyncio.to_thread(
                            model.estimate_plane_touch_z,
                            float(det["area"]),
                            (float(det["center_u"]), float(det["center_v"])),
                            capture_pose=pose,
                            size_mm=block_edge,
                        )
                    )
                except ValueError:
                    continue  # 单个方形先验不符（误识别）不拖垮整帧联合估计
        return estimates


__all__ = [
    "CameraCalibrationSession",
    "HomographySessionError",
    "HomographySweepService",
    "SweepRecord",
]
