"""平面标定会话服务（issue #649 模块 2；#660/#661 高度全触摸化；#672 期 3 序列引擎形态）：
盘面 + 台面触摸标定。

前置：模块 1（相机模型）已发布——会话启动时校验，未发布明确报「请先完成相机模型标定」。

高度只信触摸（issue #660/#661）：面积口径估高对掩码面积漂移灵敏（±1% 面积 ≈ ∓1.67mm，
印刷反锯齿渗色/光照日变化实锤把块高从 27.6 压到 26.3mm，真值约 30），全部退出指令 z
链路——块高 = anchor（模块 1 块顶触摸）− 盘面触摸，差分后吸盘压缩量两端相消。
**槽位印刷与托盘盘面同平面（用户现场纠正：槽没有深度）——「盘面触摸」即触托盘表面
任意空位**，无需对准槽位；触 1-3 点取中位（兼测盘面倾斜/单次误触）。

流程 = 显式动作序列 ``PLANE_SEQUENCE``（issue #672 期 3 PR-B，序列即数据）：
``slot`` 盘面步（必需多点步）→ ``table`` 台面步（必需多点步）。步骤 id 与旧
phase 值一致（slot/table），游标派生 phase 保持前端语义连续。多点步 confirm 载荷
``{"action": "touch"|"capture"|"grid_sweep"}`` 逐次承载子动作（触摸入账是存档
唯一来源；拍照/网格扫是可选交叉校验：逐检测面积口径估 z 落日志，与触摸中位偏差
>3mm 警告不阻断；一帧某色 ≥2 个检测 → 该色当帧不入账 + 警告，文案指向「托盘上
可能残留物块」）；缺省 confirm = 阶段完成确认（slot 步即原 confirm_slots 语义、
table 步即原 confirm_table：sanity 台面 ≥ 盘面 − 3mm 只警告不阻断，
``store.update_plane_archives`` 写入并热更新，沿 publish 既有通知机制，指纹变化
一次失效链触发一次）。

会话状态与序列游标由 ``PlaneCalibrationService`` 持有（引擎不持久化，重启丢会话，
#672 裁决 4/6）；旁路操作 start / jog / cancel / status 不进序列（裁决 3/4）。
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
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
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


def is_valid_jog_step_mm(step_mm: float) -> bool:
    """会话内平移点动步长合法性：步长表首尾闭区间（issue #667 期 4b）。

    统一面板（ArmMovePanel）步长滑块为自由整数值，白名单粒度退役；安全上限
    不变——超过表内最大档（10mm）依旧拒绝（贴近工件触摸时大步长危险）。
    homography/plane 两会话共用本单点实现。
    """
    return JOG_TRANSLATION_STEPS_MM[0] <= step_mm <= JOG_TRANSLATION_STEPS_MM[-1]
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
    """一次平面标定会话的全量状态（序列步骤间的唯一传递通道，规范 §2.2 硬条款 1）。

    阶段由序列游标派生（当前步骤 id = slot/table，完成即 done），不再落显式字段。
    """

    color: str  # 标定块颜色（英文）
    grid_step_mm: float
    shape: GridShape
    stored: StoredCameraModel  # 模块 1 已发布模型的不可变快照（anchor_touch_z/reference_pose 取自这里）
    slot_waypoint: str = TARGET_AREA_OBS  # 阶段 A 观察位（= 模块 1 标定观察位，按 reference_pose 反查，会话内一致）
    table_waypoint: str = SOURCE_AREA_OBS  # 阶段 B 观察位（源区台面）
    slot_touch_samples: list[float] = field(default_factory=list)  # 盘面触摸 z（米，issue #660 存档来源）
    table_touch_samples: list[float] = field(default_factory=list)  # 块顶触摸 z（米）
    slot_samples: dict[str, list[float]] = field(default_factory=dict)  # 槽身份(颜色) → 面积估高交叉校验样本
    slot_counts: dict[str, int] = field(default_factory=dict)  # 每槽入账帧数（前端计数表）
    slot_skipped: dict[str, int] = field(default_factory=dict)  # 每槽因同色多检跳过的帧数
    table_samples: list[float] = field(default_factory=list)  # 台面阶段块顶面积估高交叉校验样本
    warnings: list[str] = field(default_factory=list)
    grid_index: int = 0  # 网格扫游标（阶段切换归零，issue #652）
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


@dataclass
class PlaneStepDeps:
    """plane 序列步骤共享依赖束（会话级：motion/collector 随会话重建注入）。

    统一构造签名使 ``PLANE_SEQUENCE`` 可被逐类实例化（序列即数据）；步骤零会话
    状态——全部会话状态在 ``PlaneCalibrationSession``（ctx）上。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询
    config: AppConfig  # anchor_min_drop / vision_backend / 面积先验
    store: CameraModelStore  # 全局相机模型存储（组合根唯一实例）
    motion: Any  # HomographyMotion（网格扫移动）
    collector: "PlaneSampleCollector"  # 阶段采样协作者（touch/capture/grid_sweep 共用单点实现）
    log: Callable[[str, str], None]  # (action, message) 日志回调


class PlaneSampleCollector:
    """阶段采样协作者：slot/table 两步骤共用的子动作单点实现（照 SweepPointScanner 先例）。

    阶段身份是显式参数（``phase`` ∈ slot/table，由步骤自身传入）而非会话隐式
    状态——删除任一步骤不影响另一阶段的采样语义（规范 §2.2 硬条款 1）。
    """

    def __init__(
        self,
        *,
        robot,
        motion,
        waypoints,
        detection: DetectionService | None,
        config: AppConfig | None,
        get_context: Callable | None,
        log: Callable[[str, str], None],
    ):
        self._robot = robot
        self._motion = motion
        self._waypoints = waypoints
        self._detection = detection
        self._config = config
        self._get_context = get_context
        self._log = log

    async def touch(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """记录一次触摸（阶段 A 盘面任意空位 / 阶段 B 标定块顶面）：GETPOSE z 入账。

        高度只信触摸（issue #660/#661）：面积估高对掩码面积漂移灵敏，已退出指令 z 链路。
        校验当前 z 比本阶段观察位至少低 anchor_min_drop_m（防把观察位高度当触摸，
        issue #190 同口径）。
        """
        pose = await self._robot.get_pose()
        waypoint = session.table_waypoint if phase == "table" else session.slot_waypoint
        obs = self._waypoints.get(waypoint)
        min_drop = self._config.anchor_min_drop_m
        if obs is not None and obs.z - pose.z < min_drop:
            target = "盘面" if phase == "slot" else "标定块顶面"
            raise PlaneCalibrationError(
                f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                f"请先点动下降轻触{target}（z 至少比观察位低 {min_drop * 1000:.0f}mm），再记录触摸"
            )
        samples = session.slot_touch_samples if phase == "slot" else session.table_touch_samples
        samples.append(pose.z)
        self._log(
            "plane_calibration_touch",
            f"触摸入账（阶段 {phase}）: z={pose.z * 1000:.1f}mm（第 {len(samples)} 点）",
        )
        return {
            "ok": True,
            "phase": phase,
            "touch_z": pose.z,
            "slot_touch_count": len(session.slot_touch_samples),
            "table_touch_count": len(session.table_touch_samples),
        }

    async def capture(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """原地手动拍一帧并入账（当前臂位姿，朝向闸校验）——面积估高仅作交叉校验。"""
        return await self._capture_and_account(session, phase)

    async def grid_sweep(self, session: PlaneCalibrationSession, phase: str, index: int | None = None) -> dict:
        """自动网格扫一个点：移臂（以观察位为中心、朝向锁 reference_pose）→ 拍照 → 入账。

        index 为全局点序号；缺省按游标推进，扫完 shape 全部点后 grid_done=True
        （前端循环停止；更多帧可经 capture / jog + capture 补充）。
        """
        center = self._grid_center(session, phase)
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
        result = await self._capture_and_account(session, phase)
        result["index"] = idx
        result["grid_index"] = session.grid_index
        result["grid_total"] = total
        result["grid_done"] = session.grid_done
        return result

    # ─── 内部 ───

    async def _capture(self) -> str:
        """统一标定拍照（共享原语），错误转会话业务错误（REST 502）。"""
        try:
            return await capture_task_card(self._get_context)
        except CaptureError as exc:
            raise PlaneCalibrationError(exc.detail, status_code=exc.status_code) from exc

    async def _estimate_color(
        self, session: PlaneCalibrationSession, image_path: str, color: str, pose, phase: str
    ) -> list[float]:
        """一帧单色检测 → 逐检测估平面接触 z（面积口径 #639，共享原语 estimate_touch_zs）。

        档案查询用会话实际观察位（阶段 A=模块 1 标定观察位、阶段 B=源区台面），
        非默认观察位标定不落到错误 waypoint。单个方形先验不符（误识别）只跳过
        该检测，不拖垮整帧。
        """
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise PlaneCalibrationError(f"无法读取图像: {image_path}")
        waypoint = session.table_waypoint if phase == "table" else session.slot_waypoint
        detections, _ = await detect_frame(
            self._detection, image, color, waypoint, vision_backend=self._config.vision_backend
        )
        block_edge = float(getattr(self._config, "block_edge_mm", 30.0))
        zs = await estimate_touch_zs(session.stored.model, detections, pose, block_edge)
        return [z for z in zs if z is not None]

    def _grid_center(self, session: PlaneCalibrationSession, phase: str) -> RobotPose:
        """网格中心：阶段 A = 模型标定基准（reference_pose，托盘观察位）；
        阶段 B = 源区观察位（朝向统一锁 reference_pose）。
        """
        ref = session.stored.model.reference_pose
        if phase == "slot":
            return replace(ref, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)
        source = self._waypoints.get(SOURCE_AREA_OBS)
        if source is None:
            raise PlaneCalibrationError("源区观察位未示教，请先在点位与校核页示教")
        return replace(source, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)

    async def _capture_and_account(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """拍一帧并入账：朝向闸 → 拍照 → 逐色检测入账（阶段 A 全六色 / 阶段 B 只检标定色）。

        面积估高样本仅作交叉校验（issue #660 后不再是存档来源）；逐检测估高值逐帧落日志
        （观测缺口：漂移回溯需要帧级数值，不能只记计数）。
        """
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
        if phase == "slot":
            for color in SLOT_COLORS:
                estimates = await self._estimate_color(session, image_path, color, pose, phase)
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
            estimates = await self._estimate_color(session, image_path, session.color, pose, phase)
            session.table_samples.extend(estimates)
            detail[session.color] = {"count": len(estimates)}
            if estimates:
                z_detail[to_zh(session.color)] = [round(z * 1000.0, 1) for z in estimates]
        session.last_capture = {"image_filename": Path(image_path).name, "detail": detail}
        self._log(
            "plane_calibration_capture",
            f"拍摄入账（阶段 {phase}，交叉校验）: "
            + (
                f"槽样本 {dict(session.slot_counts)}，帧估高 {z_detail}"
                if phase == "slot"
                else f"块顶样本 {len(session.table_samples)}，帧估高 {z_detail}"
            ),
        )
        return {
            "ok": True,
            "phase": phase,
            "last_capture": session.last_capture,
            "slot_counts": dict(session.slot_counts),
            "slot_skipped": dict(session.slot_skipped),
            "table_sample_count": len(session.table_samples),
            "warnings": list(session.warnings),
        }


class PlaneStep(CalibrationStep):
    """plane 序列步骤基类：统一持依赖束（构造签名一致，序列可按类实例化）。"""

    def __init__(self, deps: PlaneStepDeps):
        self._deps = deps


class PlanePhaseStep(PlaneStep):
    """阶段步（必需多点步）：confirm 载荷 ``{"action"}`` 分派子动作逐次推进。

    - ``touch``：触摸入账（存档唯一来源，issue #660/#661 全触摸链）；
    - ``capture``：原地拍一帧（可选交叉校验）；
    - ``grid_sweep``（可带 ``{"index"}``）：自动网格扫一个点（可选交叉校验）；
    - 缺省（无 action）：阶段完成确认（``_finish_phase``，done=True 推进游标）。

    子动作全部 done=False（多点步逐次推进，不推进游标）；阶段身份 ``phase`` 由
    子类声明，作为采样协作者的显式参数（非会话隐式状态）。
    """

    phase: str = ""  # "slot" | "table"——阶段身份（采样判据）

    async def confirm(self, session: PlaneCalibrationSession, payload: dict | None = None) -> dict:
        action = (payload or {}).get("action")
        if action is None:
            result = await self._finish_phase(session)
        elif action == "touch":
            result = await self._deps.collector.touch(session, self.phase)
        elif action == "capture":
            result = await self._deps.collector.capture(session, self.phase)
        elif action == "grid_sweep":
            result = await self._deps.collector.grid_sweep(session, self.phase, (payload or {}).get("index"))
        else:
            raise PlaneCalibrationError(
                f"未知子动作: {action}（可用: touch / capture / grid_sweep；缺省为阶段完成确认）"
            )
        result.setdefault("done", False)
        result["step"] = self.id
        return result

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        raise NotImplementedError  # 子类实现（slot/table 阶段完成语义）


class SlotBottomStep(PlanePhaseStep):
    """盘面步（阶段 A，必需多点步）：触摸入账存档 + 可选拍照交叉校验，缺省确认 = 盘面确认。

    确认语义（原 confirm_slots）：盘面 = 触摸中位；块高 = anchor − 盘面（差分触摸链）；
    面积估高交叉校验只警告不阻断；完成后网格游标归零（issue #652，阶段 B 网格中心
    切到源区观察位，游标不归零会因越界不可达）。无触摸样本时显式拒绝（触摸是唯一
    存档来源，本步不完成、游标不动）。
    """

    id = "slot"
    label = "盘面标定"
    phase = "slot"
    skippable = False

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        deps = self._deps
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
            deps.log(
                "plane_calibration_cross_check",
                f"盘面交叉校验: 触摸 {slot_floor * 1000:.1f}mm vs 视觉估高 {vision_median * 1000:.1f}mm"
                f"（偏差 {deviation_mm:+.1f}mm）",
            )
            if abs(deviation_mm) > CROSS_CHECK_TOLERANCE_M * 1000.0:
                session.warnings.append(
                    f"视觉估高与触摸盘面偏差 {deviation_mm:+.1f}mm（限 ±{CROSS_CHECK_TOLERANCE_M * 1000:.0f}mm）"
                    "——存档以触摸为准；偏差大说明印刷渗色/光照漂移明显，视觉估高仅作参考"
                )
        # 阶段切换重置网格游标（issue #652）：阶段 B 网格中心切到源区观察位，
        # 游标若不归零，阶段 B 网格扫会因游标越界而不可达
        session.grid_index = 0
        session.grid_done = False
        deps.log(
            "plane_calibration_confirm_slots",
            f"盘面确认: {slot_floor:.4f}m（{len(session.slot_touch_samples)} 次触摸），"
            f"块高 {session.block_height_m * 1000:.1f}mm，进入阶段 B（把标定块挪到源区台面）",
        )
        return {"ok": True, "done": True, "step": self.id, **session.view()}

    def view(self, session: PlaneCalibrationSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "slot_touch_count": len(session.slot_touch_samples),
            "covered_slots": sum(1 for values in session.slot_samples.values() if values),
            "grid_index": session.grid_index,
            "grid_total": session.shape.total_points,
            "grid_done": session.grid_done,
        }


class TableStep(PlanePhaseStep):
    """台面步（阶段 B，必需多点步）：块顶触摸取中位，缺省确认 = 台面确认并发布。

    确认语义（原 confirm_table）：台面 = 块顶触摸中位 − 块高；sanity（台面 ≥ 盘面
    −3mm）与交叉校验警告不阻断；``store.update_plane_archives`` 写入并热更新
    （沿 publish 既有通知机制，指纹变化一次失效链触发一次）。无块顶触摸样本时
    显式拒绝（本步不完成、游标不动）；写盘失败同样不完成（会话保留可重试）。
    发布成功后会话由服务 teardown（终态）。
    """

    id = "table"
    label = "台面标定"
    phase = "table"
    skippable = False

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        deps = self._deps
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
            deps.log(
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
            stored = await asyncio.to_thread(deps.store.update_plane_archives, archives)
        except ValueError as exc:
            raise PlaneCalibrationError(str(exc)) from exc
        deps.log(
            "plane_calibration_confirm_table",
            f"平面存档已发布: 盘面 {session.slot_floor_touch_z:.4f}m，台面 {table_touch:.4f}m"
            f"（已热更新，指纹 {stored.fingerprint[:8]}…）",
        )
        return {
            "ok": True,
            "done": True,
            "step": self.id,
            "published": True,
            "fingerprint": stored.fingerprint,
            "slot_floor_touch_z": session.slot_floor_touch_z,
            "table_touch_z": table_touch,
            "block_height_m": session.block_height_m,
            "warnings": session.warnings,
        }

    def view(self, session: PlaneCalibrationSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "table_touch_count": len(session.table_touch_samples),
            "slot_floor_touch_z": session.slot_floor_touch_z,
            "block_height_m": session.block_height_m,
        }


# 序列即数据（issue #672 期 3 PR-B）：plane 流程的唯一声明——盘面步 → 台面步，
# 删/换一步只改本元组；两步均必需（触摸是存档唯一来源，无可选增强件）。
PLANE_SEQUENCE: tuple[type[PlanePhaseStep], ...] = (
    SlotBottomStep,
    TableStep,
)


class PlaneCalibrationService:
    """平面标定深模块（序列引擎形态，issue #672 期 3 PR-B）；REST adapter 只做请求校验和错误转换。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``PLANE_SEQUENCE`` 实例化步骤；序列推进经 ``prepare_step`` / ``confirm_step``
    / ``skip_step``（旧 capture/touch/grid_sweep/confirm_slots/confirm_table 五端点
    已删，#672 裁决 2 无兼容期）。旁路操作（start/cancel/jog）不进序列，留在本
    服务（裁决 3/4）。``phase`` 字段语义由游标派生（= 当前步骤 id slot/table，
    序列完成为 done），步骤 id 与旧 phase 值一致，前端语义连续。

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
        self._runner: SequenceRunner | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> PlaneCalibrationSession:
        if self._session is None:
            raise PlaneCalibrationError("未开始平面标定会话")
        return self._session

    def _current_step_id(self) -> str | None:
        """当前步骤 id（会话存活期间 runner 与会话同建同清）。"""
        if self._runner is None:
            return None
        return self._runner.current_id

    def _build_sequence(self) -> tuple[PlaneStep, ...]:
        """按 PLANE_SEQUENCE 实例化本会话步骤（会话级依赖 motion/collector 随会话注入）。"""
        deps = PlaneStepDeps(
            robot=self._robot,
            waypoints=self._waypoints,
            config=self._config,
            store=self._store,
            motion=self._motion,
            collector=PlaneSampleCollector(
                robot=self._robot,
                motion=self._motion,
                waypoints=self._waypoints,
                detection=self._detection,
                config=self._config,
                get_context=self._get_context,
                log=self._log,
            ),
            log=self._log,
        )
        return tuple(step_cls(deps) for step_cls in PLANE_SEQUENCE)

    def _aggregate_view(
        self, session: PlaneCalibrationSession, result: dict | None = None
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
        """清会话（含序列游标）与运动引用——序列完成（台面发布）/ cancel 共用。"""
        self._session = None
        self._runner = None
        self._motion = None
        self._jog_motion = None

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
        """会话全量状态（前端切页恢复用；无会话时 active=False）。

        含序列聚合（sequence/current/view，#672 期 3）与游标派生 phase。
        """
        if self._session is None:
            return {"active": False}
        return self._aggregate_view(self._session)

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
        async with self._operation_lock:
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
            self._runner = SequenceRunner(self._build_sequence())
            self._log(
                "plane_calibration_start",
                f"平面标定开始: {color_en}（阶段 A 槽底，请撤走托盘上所有物块；"
                f"网格 {shape.name} × {grid_step_mm:.0f}mm）",
            )
            return {"ok": True, "phase": "slot", "color": color_en, "grid_step_mm": grid_step_mm, "shape": shape.name}

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict:
        """当前步骤就位（plane 两步均为人工点动就位，基类缺省无操作）；不推进游标。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.prepare_step(session, step_id, payload)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            return result

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict:
        """确认推进（多点步载荷 action 分派子动作、缺省为阶段完成确认）；序列完成（台面发布）时清会话。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.confirm_step(session, step_id, payload)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    async def skip_step(self, step_id: str) -> dict:
        """跳过当前可选步骤（plane 两步均必需，基类拒绝）。"""
        session = self._require_session()
        async with self._operation_lock:
            try:
                result = await self._runner.skip_step(session, step_id)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    # ─── 旁路操作（#672 裁决 3/4：不进序列）───

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict:
        """平移点动（仅 x/y/z，复用垂直度尖点平移步长表；旋转不提供，朝向锁死）。

        两阶段（slot/table）均放行：触摸就位依赖人工点动下降（z 向）与换位（x/y 向）。
        """
        async with self._operation_lock:
            self._require_session()
            if direction not in (-1, 1):
                raise PlaneCalibrationError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise PlaneCalibrationError("axis 必须为 x/y/z（平面标定点动仅平移）")
            if not is_valid_jog_step_mm(translation_step_mm):
                raise PlaneCalibrationError("无效的平移步长")
            if self._jog_motion is None:
                raise PlaneCalibrationError("运动会话未建立", status_code=409)
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            self._log("plane_calibration_jog", f"点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm")
            return {"ok": True, "phase": self._current_step_id() or "done"}

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不写入任何存档。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            self._teardown()
            self._log("plane_calibration_cancel", "平面标定已取消")
            return {"ok": True, "active": False}


__all__ = [
    "DEFAULT_GRID_STEP_MM",
    "JOG_TRANSLATION_STEPS_MM",
    "MIN_SLOTS_FOR_COVERAGE",
    "MIN_SLOT_SAMPLES",
    "PLANE_SEQUENCE",
    "PlaneCalibrationError",
    "PlaneCalibrationService",
    "PlaneCalibrationSession",
    "PlanePhaseStep",
    "PlaneSampleCollector",
    "PlaneStep",
    "PlaneStepDeps",
    "SlotBottomStep",
    "SLOT_COLORS",
    "TableStep",
]
