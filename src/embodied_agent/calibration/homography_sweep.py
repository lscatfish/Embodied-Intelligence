"""九点标定扫点会话服务（issue #127 从 gui/routes.py 提取）。

持有标定会话状态（dataclass）并编排 网格 move_to → GETPOSE 实测 → 拍照 →
DetectionService 检测 → 平移恒等式合成 → 状态机推进；路由只做参数校验 + 转发。

合成依据相机纯平移恒等式：像素(臂在Pᵢ拍固定块) ≡ 像素(观察位拍「块+(P_obs−Pᵢ)」)，
故 world = F + (P_obs − Pᵢ)，Pᵢ 取移动后实测位姿。物块全程不动，F 的 xy 复用于
全部点对；F 的 z 即该层 anchor_z（≈物块顶面）。

检测统一走 DetectionService（与颜色标定/业务识别同一管线，策略=仅档案，无档案回退
默认阈值，issue #94 语义）；档案存在但空检时直接失败并引导重采，不允许 UNION/fallback。

网格形状由 GridShape 对象体系管理（grid_shapes.py）：会话持有形状对象，
total_points/offsets 全部走形状属性，N 点扩展只动形状类（issue #128）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.grid_shapes import DEFAULT_SHAPE, GridShape, resolve_shape
from embodied_agent.calibration.homography_catalog import (
    CALIB_DIR,
    PURPOSE_LABELS,
    PURPOSE_WAYPOINTS,
    PURPOSES,
    REPROJ_WARN_PX,
    CatalogChange,
    ChangeKind,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.calibration.tool_tip import tip_offset_world
from embodied_agent.config import AppConfig
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.opencv.homography import HomographyModel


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
        """人工剔除（review 阶段）：置 skipped + excluded 标记（与检测失败区分，前端重扫判定用）。"""
        self.status = "skipped"
        self.fail_reason = "人工剔除（误识别）"
        self.excluded = True


@dataclass
class HomographySession:
    """一次标定会话的全量状态。phase: anchor=待对齐确认 / sweep=扫点中 / review=待复核。"""

    waypoint: str
    layer_name: str
    color: str
    grid_step_mm: float
    shape: GridShape
    purpose: str | None = None  # 层用途（issue #159）：finish 时层写入对应用途子文件夹
    anchor: dict | None = None  # anchor 对齐时法兰位姿 F {"x","y","z"}（米）
    point_index: int = 0  # 游标：下一个待扫点序号
    records: list[SweepRecord] = field(default_factory=list)
    phase: str = "anchor"

    def __post_init__(self) -> None:
        if not self.records:
            self.records = [SweepRecord() for _ in range(self.total_points)]

    @property
    def total_points(self) -> int:
        return self.shape.total_points

    def view(self) -> dict:
        """会话全量状态（前端切页恢复用）。"""
        return {
            "active": True,
            "phase": self.phase,
            "waypoint": self.waypoint,
            "layer_name": self.layer_name,
            "color": self.color,
            "grid_step_mm": self.grid_step_mm,
            "shape": self.shape.name,  # 网格形状注册名（issue #128，前端恢复显示用）
            "purpose": self.purpose,  # 层用途（issue #132，前端恢复显示用）
            "anchor": self.anchor,
            "point_index": self.point_index,
            "total_points": self.total_points,
            "records": [r.to_dict() for r in self.records],
        }


class HomographySweepService:
    """标定扫点会话服务：编排网格扫点/点对合成/检测/求解保存（单会话语义）。

    依赖经构造注入：robot（None 时 anchor/sweep 报 503）、waypoints（点位示教查询 +
    观察位取值）、get_context（取 vision 的拍照/热更新能力）、detection（色块检测）、
    config（vision_backend 决定检测策略）、logger（None 则静默）、homography_dir（标定落盘根）。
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
        homography_dir: str | None = None,
        catalog: HomographyCatalog | None = None,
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
        self._catalog = catalog or HomographyCatalog(
            homography_dir or CALIB_DIR,
            on_change=self._reload_backend,
        )
        self._session: HomographySession | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> HomographySession:
        if self._session is None:
            raise HomographySessionError("未开始标定会话")
        return self._session

    def _require_robot(self):
        if self._robot is None:
            raise HomographySessionError("机器人服务未注入", status_code=503)
        return self._robot

    def _reload_backend(self, change: CatalogChange) -> None:
        """标定写盘后热更新识别后端（免重启）。VM 模式下 VisionService 静默跳过。"""
        ctx = self._get_context()
        if ctx is not None:
            if change.kind is ChangeKind.REMOVE:
                ctx.vision.remove_calibration(change.waypoint)
            else:
                ctx.vision.reload_calibration(change.waypoint)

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
        layer_name: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        purpose: str | None = None,
    ) -> dict:
        """串行创建会话，避免与在途取消或扫点交错。"""
        async with self._operation_lock:
            return await self._start(
                waypoint=waypoint,
                layer_name=layer_name,
                color=color,
                grid_step_mm=grid_step_mm,
                force=force,
                shape_name=shape_name,
                purpose=purpose,
            )

    async def _start(
        self,
        *,
        waypoint: str,
        layer_name: str,
        color: str,
        grid_step_mm: float,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        purpose: str | None = None,
    ) -> dict:
        """开始标定新层。不移动机器人——用户已用示教器把吸盘对准物块（anchor 预备位）。

        purpose: 层用途（issue #159，tray_floor/tray_block_top），层写入对应用途子文件夹；
        None = 标准层（平铺，仅无用途观察位）。已有进行中会话时抛 409（前端弹确认后以 force=true 重试）。
        """
        if self._session is not None and not force:
            raise HomographySessionError(
                {"message": "已有进行中的标定会话", "session": self.session_view()}, status_code=409
            )
        if purpose is not None and purpose not in PURPOSES:
            raise HomographySessionError(f"未知层用途: {purpose!r}（合法值: {list(PURPOSES)}）")
        if purpose is not None and waypoint not in PURPOSE_WAYPOINTS:
            raise HomographySessionError(
                f"观察位 {waypoint} 不支持用途层标定（用途层观察位: {sorted(PURPOSE_WAYPOINTS)}）"
            )
        if purpose is None and waypoint in PURPOSE_WAYPOINTS:
            raise HomographySessionError(f"观察位 {waypoint} 必须指定层用途（合法值: {list(PURPOSES)}）")
        if self._waypoints.get(waypoint) is None:
            raise HomographySessionError(f"点位 {waypoint} 未示教，请先在点位与校核页示教")
        try:
            shape = resolve_shape(shape_name)
        except LookupError as exc:
            raise HomographySessionError(str(exc)) from exc
        self._session = HomographySession(
            waypoint=waypoint,
            layer_name=layer_name,
            color=color,
            grid_step_mm=grid_step_mm,
            shape=shape,
            purpose=purpose,
        )
        if self._motion_manager is None:
            self._session = None
            raise HomographySessionError("运动管理器未注入", status_code=503)
        self._motion = await self._motion_manager.start_homography()
        purpose_hint = f"，用途={PURPOSE_LABELS[purpose]}" if purpose else ""
        self._log(
            "homography_start",
            f"{shape.label}标定开始: {waypoint}/{layer_name}（{color}，{shape.total_points} 点，步长 {grid_step_mm:.0f}mm{purpose_hint}，待 anchor 对齐）",
        )
        return {
            "ok": True,
            "phase": "anchor",
            "waypoint": waypoint,
            "layer_name": layer_name,
            "purpose": purpose,
            "total_points": shape.total_points,
        }

    async def anchor(self) -> dict:
        """等待当前原子操作后执行 anchor。"""
        async with self._operation_lock:
            return await self._anchor()

    async def _anchor(self) -> dict:
        """anchor 对齐确认：GETPOSE 记录物块世界坐标 F，臂自动回观察位进入扫点。

        物块全程不动，F 的 xy 复用于全部点对；F 的 z 即该层 anchor_z（≈物块顶面）。
        F 的 xy 语义（issue #291）：用户以杯尖对尖，GETPOSE 记的是法兰位姿——
        有工具尖点 t̄ 时按锚点真实姿态补偿为杯尖（物块中心）XY，否则为法兰 XY。
        issue #190 校验链（#161/#181 诊断定案）：臂必须先降到物块正上方——当前 z 比
        观察位 z 至少低 anchor_min_drop_m（默认 50mm），否则拒绝记录（防臂停在观察位
        直接 anchor 把相机高度当块顶）。拒绝时会话停在 anchor 阶段，移臂后可重试。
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
                "homography_anchor_rejected",
                f"anchor 拒绝: 当前 z={pose.z * 1000:.0f}mm 未比观察位 z={obs.z * 1000:.0f}mm 低 {min_drop * 1000:.0f}mm 以上",
            )
            raise HomographySessionError(
                f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                f"请先把臂移到物块正上方（z 至少比观察位低 {min_drop * 1000:.0f}mm），再确认 anchor"
            )
        # 杯尖补偿（issue #291 工具刚体标定）：GETPOSE 记的是法兰位姿，而用户以杯尖
        # 对尖——斜杯时法兰 XY ≠ 物块中心。有 t̄ 时按锚点真实姿态把法兰 XY 补偿为
        # 杯尖（物块中心）XY，否则维持旧口径（地图基准含杯尖偏移）。
        anchor_x, anchor_y = pose.x, pose.y
        tip_offset = None
        tool_tip = self._tool_tip_reader() if self._tool_tip_reader is not None else None
        if tool_tip is not None:
            tip_offset = tip_offset_world(pose.quaternion, tool_tip)
            anchor_x += tip_offset[0]
            anchor_y += tip_offset[1]
        session.anchor = {"x": anchor_x, "y": anchor_y, "z": pose.z}
        await self._motion.return_to_observation(session.waypoint)
        session.phase = "sweep"
        tip_note = (
            f"，杯尖补偿 {tip_offset[0] * 1000.0:+.1f},{tip_offset[1] * 1000.0:+.1f}mm"
            if tip_offset is not None
            else ""
        )
        self._log(
            "homography_anchor",
            f"anchor 对齐: 物块世界=({anchor_x * 1000:.1f},{anchor_y * 1000:.1f})mm，"
            f"anchor_z={pose.z:.4f}m{tip_note}（已回观察位）",
        )
        return {"ok": True, "phase": "sweep", "anchor": session.anchor}

    async def sweep(self, index: int | None = None) -> dict:
        """串行完成单个扫点；取消会等待该原子操作结束。"""
        async with self._operation_lock:
            return await self._sweep(index)

    async def _sweep(self, index: int | None = None) -> dict:
        """扫一个点：臂移到网格位姿 → 拍照 → DetectionService 检测 → 合成点对。

        检测失败不报错——自动跳过该点（前端可指定 index 重扫）；缺省按游标顺序扫，
        全部点扫完进入 review 阶段。
        """
        session = self._require_session()
        if session.phase == "anchor":
            raise HomographySessionError("请先完成 anchor 对齐确认")
        robot = self._require_robot()
        total = session.total_points
        idx = index if index is not None else session.point_index
        if index is None and session.phase == "review":
            raise HomographySessionError(f"{total} 点已扫完，请复核后 finish（或指定 index 重扫）")
        if not 0 <= idx < total:
            raise HomographySessionError(f"点序号越界: {idx}")

        obs = self._waypoints.get(session.waypoint)
        step_m = session.grid_step_mm / 1000.0
        dx, dy = session.shape.offsets(step_m)[idx]
        await self._motion.move_sweep(replace(obs, x=obs.x + dx, y=obs.y + dy))
        pose_i = await robot.get_pose()  # 实测位姿：恒等式按实际到达位置合成

        ctx = self._get_context()
        try:
            image_path = await ctx.vision.capture_task_card()
        except Exception as exc:
            raise HomographySessionError(f"CAPTURE 失败: {exc}", status_code=502) from exc
        if not image_path:
            raise HomographySessionError("拍照后未等到新图片，请检查冒烟服务或 VM 连接")
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise HomographySessionError(f"无法读取图像: {image_path}")

        color = session.color
        # OpenCV 模式：仅档案策略（无档案回退默认）；VM 模式：保持纯默认阈值
        policy = (
            SearchPolicy.PROFILE_THEN_DEFAULT if self._config.vision_backend == "opencv" else SearchPolicy.DEFAULT_ONLY
        )
        detections, profile_status = await asyncio.to_thread(
            self._detection.detect, image, color, session.waypoint, policy=policy
        )
        record = session.records[idx]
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
            # 检测失败按档案状态分案指路（同旧 collect 的引导文案），自动跳过该点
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
            session.point_index = idx + 1
            if session.point_index >= total:
                session.phase = "review"
        self._log(
            "homography_sweep",
            f"点 {idx + 1}/{total}: {record.status}"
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
            "status": record.status,
            "pixel_xy": record.pixel_xy,
            "world_xy": record.world_xy,
            "image_filename": record.image_filename,
            "detection": record.detection,
            "fail_reason": record.fail_reason,
            "color_profile": profile_status,
            "collected": session.point_index,
            "total": total,
            "phase": session.phase,
        }

    def exclude(self, index: int) -> dict:
        """复核环节剔除误识别点：状态置 skipped + excluded 标记（finish 只取 confirmed 点对）。"""
        session = self._require_session()
        if session.phase != "review":
            raise HomographySessionError("剔除仅复核（review）阶段可用")
        if not 0 <= index < session.total_points:
            raise HomographySessionError(f"点序号越界: {index}")
        record = session.records[index]
        if record.status != "confirmed":
            raise HomographySessionError(f"点 {index + 1} 非 confirmed，无需剔除")
        record.mark_excluded()
        self._log("homography_exclude", f"点 {index + 1}/{session.total_points} 已人工剔除")
        return {"ok": True, "index": index}

    async def finish(self, anchor_z: float | None = None) -> dict:
        """串行完成求解发布，避免与取消交错。"""
        async with self._operation_lock:
            return await self._finish(anchor_z)

    async def _finish(self, anchor_z: float | None = None) -> dict:
        """求解并保存标定层：作用域首层自动成为默认层；保存后热更新识别后端（免重启）。

        anchor_z 缺省取 anchor 时刻法兰 Z，可用参数手动修正（前端 finish 前可改）。
        会话带 purpose（issue #159）时，层保存进对应用途子文件夹——用途即目录，无指派。
        issue #190 质量门：anchor_z 距观察位 z 不足 anchor_min_drop_m、或 confirmed 点占比
        低于 sweep_min_confirmed_ratio 时产生 warnings（入日志 + 响应，不阻断，保持可救场）。
        """
        session = self._require_session()
        pairs = [(tuple(r.pixel_xy), tuple(r.world_xy)) for r in session.records if r.status == "confirmed"]
        if len(pairs) < 4:
            raise HomographySessionError(f"点对不足（{len(pairs)}/4 最低要求）")
        z = anchor_z if anchor_z is not None else session.anchor["z"]
        # issue #190 质量门：警告不阻断（保持可救场），入日志与响应，前端弹提示
        warnings: list[str] = []
        obs = self._waypoints.get(session.waypoint)
        min_drop = self._config.anchor_min_drop_m
        if obs is not None and obs.z - z < min_drop:
            warnings.append(
                f"anchor_z 与观察位 z 之差仅 {(obs.z - z) * 1000:.0f}mm（阈值 {min_drop * 1000:.0f}mm），"
                "疑似在观察位做的 anchor，请复核层高度"
            )
        min_ratio = self._config.sweep_min_confirmed_ratio
        if len(pairs) < session.total_points * min_ratio:
            warnings.append(
                f"confirmed 点 {len(pairs)}/{session.total_points} 低于 {min_ratio:.0%}，"
                "覆盖率偏低，建议复核采集点（失败/剔除过多会拉低标定可信度）"
            )
        model = HomographyModel()
        try:
            # CPU 密集求解卸载到工作线程，不阻塞事件循环
            reproj = await asyncio.to_thread(model.calibrate, pairs)
        except Exception as exc:
            raise HomographySessionError(f"标定失败（点对可能退化/重复）: {exc}") from exc
        # 位移补偿基准：观察位点位即工作时的基准拍照位（此前从未写入，补偿一直空转）
        wp = self._waypoints.get(session.waypoint)
        calibration_pose = wp
        await asyncio.to_thread(
            self._catalog.publish,
            LayerDraft(
                ref=LayerRef(LayerScope(session.waypoint, session.purpose), session.layer_name),
                model=model,
                anchor_z=z,
                calibration_pose=calibration_pose,
            ),
        )
        waypoint, layer_name = session.waypoint, session.layer_name
        purpose, purpose_label = session.purpose, PURPOSE_LABELS.get(session.purpose or "", "")
        self._session = None
        self._motion = None
        self._log(
            "homography_finish",
            f"标定完成: {waypoint}/{layer_name}，{len(pairs)} 点，重投影误差 {reproj:.3f}px"
            + (f"（已存入{purpose_label}）" if purpose else "")
            + "（已热更新）",
        )
        for warning in warnings:
            self._log("homography_finish_warn", f"{waypoint}/{layer_name}: {warning}")
        return {
            "ok": True,
            "waypoint": waypoint,
            "layer_name": layer_name,
            "purpose": purpose,
            "reprojection_error_px": round(reproj, 3),
            "error_excessive": reproj > REPROJ_WARN_PX,
            "point_count": len(pairs),
            "warnings": warnings,
        }

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不发布任何标定层。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            waypoint = self._session.waypoint
            layer_name = self._session.layer_name
            self._session = None
            self._motion = None
            self._log("homography_cancel", f"标定已取消: {waypoint}/{layer_name}")
            return {"ok": True, "active": False}
