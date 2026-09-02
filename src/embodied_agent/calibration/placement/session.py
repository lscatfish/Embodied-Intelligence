# SPDX-License-Identifier: Apache-2.0
"""放置校正会话服务：自动抓放、人工六自由度点动、安全确认与样本管理。

序列引擎形态（issue #672 期 3 PR-C）：流程 = 显式动作序列 ``PLACEMENT_SEQUENCE``
（``automatic`` 自动抓放步 → ``manual`` 人工微调确认步，步骤 id 与旧 stage 值一致，
对外 ``stage`` 字段由游标派生保持前端语义连续）。automatic 步承载原
``_run_automatic`` 自动抓放编排：由 ``start()`` 锁外驱动 confirm（非用户逐次点击），
编排内部检查点 marker（stage=automatic）经依赖束回调写入、逐位同位；编排完成
（贴近托盘待人工微调）即 done=True 推进游标，进入 manual 步的 marker 由服务在
游标推进后写入（marker 的 stage 语义 = 游标派生值）。manual 步 confirm 载荷指纹
漂移防护与样本落盘（原 ``confirm`` 语义）。

会话状态与序列游标由 ``PlacementCorrectionService`` 持有（引擎不持久化，#672 裁决
4）；断线恢复走既有 marker 机制、语义逐位保持：自动编排/持物中取消进
RECOVERY_REQUIRED 保留 marker 与 gate → ``end_session(recovery_confirmed=True)``
人工确认恢复（无独立 resolve 端点）；客户端断线 15s 宽限自动取消。恢复态是服务级
阶段、包裹在序列之外（不进序列，恢复后新会话从序列头开始）。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import shutil
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable

from embodied_agent.calibration.placement.correction import (
    PlacementCorrectionStore,
    PlacementSample,
    mean_correction,
    relative_correction,
    resolve_calibration_fingerprints,
)
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.motion_hub import MotionBusyError, MotionControlHub
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.compensation_math import RigidCorrection, apply_correction
from robot_protocol.pose import RobotPose, quaternion_angle_deg, quaternion_to_rpy, rpy_to_quaternion
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS

SOURCE_WAYPOINT = SOURCE_AREA_OBS
TARGET_WAYPOINT = TARGET_AREA_OBS
TRANSLATION_STEPS_MM = (0.1, 0.5, 1.0, 2.0, 5.0, 10.0)
ROTATION_STEPS_DEG = (0.1, 0.5, 1.0, 2.0, 5.0)
MOTION_TRANSLATION_LIMIT_M = 0.03
MOTION_ROTATION_LIMIT_DEG = 15.0
ABNORMAL_TRANSLATION_M = 0.01
ABNORMAL_ROTATION_DEG = 5.0


class PlacementStage(Enum):
    """服务级生命周期（序列外状态 + 序列活跃内部态）。

    对外 ``stage`` 字段 = RUNNING 时由游标派生（当前步骤 id，即 automatic/manual），
    否则取本枚举值——值域与旧 stage 词表逐位一致（前端语义连续）。
    """

    IDLE = "idle"
    RUNNING = "running"  # 内部态：序列进行中（对外不露出，派生为步骤 id）
    COMPLETE = "complete"
    RECOVERY_REQUIRED = "recovery_required"


class PlacementCorrectionError(RuntimeError):
    """放置校正可展示业务错误。"""

    def __init__(self, detail: str, *, status_code: int = 400, reason: str = "invalid_operation") -> None:
        self.detail = detail
        self.status_code = status_code
        self.reason = reason
        super().__init__(detail)


@dataclass
class PlacementSession:
    """一次放置校正会话的全量状态（序列步骤间的唯一传递通道，规范 §2.2 硬条款 1）。

    序列相位（automatic/manual）不落字段：由服务持有的 SequenceRunner 游标派生；
    ``step`` 是自动编排的细粒度进度（prechecking/locating_block/picking/…），由
    编排路径显式更新，前端「当前步骤」文本语义连续。
    """

    lifecycle: PlacementStage = PlacementStage.IDLE
    block_color: str | None = None
    tray_color: str | None = None
    step: str | None = None
    held: bool = False
    hold_uncertain: bool = False
    raw_pose: RobotPose | None = None
    approach_pose: RobotPose | None = None
    current_pose: RobotPose | None = None
    hover_z: float | None = None
    layer_fingerprints: dict[str, str] | None = None
    block_image_path: str | None = None
    tray_image_path: str | None = None
    block_observation: dict[str, Any] | None = None
    tray_observation: dict[str, Any] | None = None
    sample: PlacementSample | None = None
    error: str | None = None


def _pose_dict(pose: RobotPose | None) -> dict[str, float] | None:
    """视图层可空包装：None 直通；序列化唯一实现在 ``RobotPose.to_dict``（issue #399）。"""
    return None if pose is None else pose.to_dict()


def _correction_dict(correction: RigidCorrection) -> dict[str, Any]:
    roll, pitch, yaw = quaternion_to_rpy(correction.quaternion)
    return {
        "translation_m": list(correction.translation),
        "quaternion": list(correction.quaternion),
        "rpy_deg": [math.degrees(roll), math.degrees(pitch), math.degrees(yaw)],
        "distance_mm": correction.distance_m * 1000.0,
        "angle_deg": correction.angle_deg,
    }


def check_motion_boundary(candidate: RobotPose, approach: RobotPose | None) -> None:
    """30mm/15° 会话硬边界（原服务静态守卫）：jog 旁路与 manual 步确认共用单点实现。"""
    if approach is None:
        raise PlacementCorrectionError("微调起始位缺失", status_code=409)
    distance = math.dist((candidate.x, candidate.y, candidate.z), (approach.x, approach.y, approach.z))
    angle = quaternion_angle_deg(candidate.quaternion, approach.quaternion)
    if distance > MOTION_TRANSLATION_LIMIT_M + 1e-12 or angle > MOTION_ROTATION_LIMIT_DEG + 1e-9:
        raise PlacementCorrectionError("拟执行点动超过 30mm/15° 会话硬边界", status_code=409, reason="motion_limit")


async def save_evidence(
    store: PlacementCorrectionStore, sample_id: str, block_image_path: str | None, tray_image_path: str | None
) -> dict[str, dict[str, str]]:
    """样本证据图落盘（原服务私有实现）：源区物块与目标区托盘识别证据必须齐全。"""

    def _copy(kind: str, source_text: str) -> tuple[str, dict[str, str]]:
        source = Path(source_text)
        if not source.is_file():
            raise FileNotFoundError(f"校正证据图不存在: {source}")
        destination = store.evidence_dir / f"{sample_id}_{kind}{source.suffix.lower()}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        return kind, {"path": destination.relative_to(store.root).as_posix(), "sha256": digest}

    if not block_image_path or not tray_image_path:
        raise ValueError("源区物块与目标区托盘识别证据必须齐全")
    entries = await asyncio.gather(
        asyncio.to_thread(_copy, "block", block_image_path),
        asyncio.to_thread(_copy, "tray", tray_image_path),
    )
    return dict(entries)


def observation_evidence(result) -> dict[str, Any]:
    """视觉识别证据纯投影（原服务静态实现）：检测明细随样本落盘。"""
    selected = result.selected
    selected_candidate = next((candidate for candidate in result.candidates if candidate.selected), None)
    return {
        "plane": result.plane,
        "color_profile": result.color_profile,
        "selection_reason": result.selection_reason,
        "selected_object": (
            {
                "kind": type(selected).__name__,
                "color": selected.color,
                "x_m": selected.x,
                "y_m": selected.y,
                "z_m": selected.z,
                "angle_deg": selected.angle,
            }
            if selected is not None
            else None
        ),
        "selected_pixel": selected_candidate.pixel if selected_candidate is not None else None,
        "calibration_pose": _pose_dict(result.calibration_pose),
        "capture_pose": _pose_dict(result.capture_pose),
        "displacement_xy_m": list(result.displacement_xy_m),
    }


def _default_stations():
    """未注入 StationProvider 的回退（测试边界）：只提供源区主观察位。"""
    from embodied_agent.agent.tasks.observation_stations import AREA_MAIN_STATIONS

    class _MainOnly:
        def stations(self, area):
            return [AREA_MAIN_STATIONS[area]]

    return _MainOnly()


@dataclass(frozen=True)
class PlacementStepDeps:
    """placement 序列步骤依赖束（会话级：编排/确认经服务回调复用会话状态与缓存）。

    统一构造签名使 ``PLACEMENT_SEQUENCE`` 可逐类实例化（序列即数据）；步骤零会话
    状态——全部会话状态在 ``PlacementSession``（ctx）上，服务私有（取消协作标志、
    marker 持久化、校正缓存）经回调注入。
    """

    robot: Any  # RobotService（位姿/吸盘 I/O）
    vision: Any  # VisionService（物块/托盘识别）
    multiview: Any  # 多目逐实例高度测量（issue #1332，块定位+高度唯一来源）
    stations: Callable[[], Any]  # 候选观察位提供者（StationProvider）
    store: PlacementCorrectionStore  # 样本与设置持久化
    config: AppConfig  # hover_clearance / z_lower / release_settle
    get_motion: Callable[[], Any]  # 运动快照守卫（缺快照 409）
    layer_fingerprints: Callable[[], dict[str, str]]  # 标定依赖指纹（漂移防护）
    current_correction: Callable[[], RigidCorrection]  # 生效校正内存快照
    refresh_correction: Callable[[], RigidCorrection]  # 样本变化后重建快照
    persist_marker: Callable[[], Awaitable[None]]  # 会话恢复标记写盘（服务闭包）
    raise_if_cancelled: Callable[[], None]  # 自动编排取消协作检查点


async def run_automatic_flow(session: PlacementSession, deps: PlacementStepDeps) -> None:
    """自动抓放编排（原服务 ``_run_automatic`` 主体，issue #672 期 3 迁入步骤）。

    源区观察 → 识别物块 → 抓取 → 目标区观察 → 识别托盘 → 计算贴近位 → 悬停贴近；
    持物检查点 marker（stage=automatic）在吸块前（hold_uncertain）与吸块后（held）
    各写一次，与原实现逐位同位。编排完成 = 贴近托盘待人工微调；进入 manual 的
    marker 由服务在游标推进后写入（marker 的 stage = 游标派生值）。
    """
    deps.raise_if_cancelled()
    motion = deps.get_motion()
    await motion.move_to_source_observation()
    deps.raise_if_cancelled()
    # 逐实例多目高度测量（issue #1332）：教学轮与生产同一测量链——块定位与
    # 高度统一来自多目（候选观察位状态机），不再走单目估高的 find_block
    from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter

    station_names = [SOURCE_WAYPOINT] + [
        station.waypoint for station in deps.stations().stations("source") if station.waypoint != SOURCE_WAYPOINT
    ]
    block_measurement = await deps.multiview.measure_block(
        session.block_color,
        size_mm=top_size_mm_for(session.block_color),
        waypoint=SOURCE_WAYPOINT,
        stations=station_names,
        motion=TaskMotionMultiviewAdapter(motion, deps.robot, area="source"),
    )
    if block_measurement.quality.status != "valid":
        raise PlacementCorrectionError(
            f"源区{session.block_color}块高度测量未过质量闸（{block_measurement.quality.status}）",
            status_code=404,
            reason="height_unresolved",
        )
    deps.raise_if_cancelled()
    # 块证据 = 多目动作绑定帧原图 + 实例元数据（issue #1332：块观测走像素候选，
    # 图片证据随绑定帧携带）
    session.block_image_path = block_measurement.bound_image_path
    session.block_observation = {
        "instance_id": block_measurement.instance_id,
        "color": block_measurement.color,
        "top_contact_z_m": block_measurement.top_contact_z_m,
    }
    session.step = "picking"
    # 抓取高度组装纳入生产单点（issue #637 → #1332 逐实例化）：z = 当前实例
    # 顶面接触 Z − 下压量（多目测量）
    pick_target = deps.vision.build_pick_target(block_measurement, press_m=deps.config.grip_press_m)
    # pick_at 内部包含下降、吸取、抬升；在调用前记录源区安全高度，确保任一子步骤异常时仍可先垂直抬升。
    session.hover_z = pick_target.z + deps.config.hover_clearance
    session.current_pose = await deps.robot.get_pose()
    session.hold_uncertain = True
    await deps.persist_marker()
    await motion.pick_block(pick_target)
    session.held = True
    session.hold_uncertain = False
    await deps.persist_marker()
    deps.raise_if_cancelled()

    session.step = "locating_tray"
    await motion.move_to_target_observation()
    deps.raise_if_cancelled()
    target_pose = await deps.robot.get_pose()
    tray_result = await deps.vision.find_tray_detailed(
        session.tray_color,
        target_pose,
        waypoint=TARGET_WAYPOINT,
    )
    if tray_result.selected is None:
        raise PlacementCorrectionError("目标区未识别到指定颜色托盘", status_code=404, reason="tray_not_found")
    deps.raise_if_cancelled()
    session.tray_image_path = tray_result.image_path
    session.tray_observation = observation_evidence(tray_result)
    raw_pose = deps.robot.compute_raw_place_target(tray_result.selected.to_place_target())
    corrected = apply_correction(raw_pose, deps.current_correction())
    margin_m = (await asyncio.to_thread(deps.store.load_settings))["approach_margin_mm"] / 1000.0
    hover = replace(corrected, z=corrected.z + deps.config.hover_clearance)
    approach = replace(corrected, z=corrected.z + margin_m)
    session.raw_pose = raw_pose
    session.approach_pose = approach
    session.current_pose = hover
    session.hover_z = hover.z
    session.step = "approaching"
    await motion.move_to_place_hover(hover)
    deps.raise_if_cancelled()
    await motion.move_near_tray(approach)
    deps.raise_if_cancelled()
    session.current_pose = approach


class AutomaticStep(CalibrationStep):
    """自动抓放步（必需）：承载自动编排的推进语义，由服务 ``start()`` 锁外驱动。

    本步确认不来自用户逐次点击：start 建会话后即在锁外 confirm 本步跑完整个
    编排（取消经服务取消协作标志在原子检查点退出）。编排完成（贴近托盘待人工
    微调）即 done=True，游标推进入 manual 步。
    """

    id = "automatic"  # 与旧 stage 值一致（游标派生 stage 保持前端语义连续）
    label = "自动抓放"
    skippable = False

    def __init__(self, deps: PlacementStepDeps):
        self._deps = deps

    async def confirm(self, session: PlacementSession, payload: dict | None = None) -> dict:
        await run_automatic_flow(session, self._deps)
        return {"ok": True, "done": True, "step": self.id}

    def view(self, session: PlacementSession) -> dict:
        return {"jog_allowed": False, "skippable": self.skippable, "progress_step": session.step}


class ManualConfirmStep(CalibrationStep):
    """人工微调确认步（必需）：jog 旁路点动（服务侧 30mm/15° 硬边界）+ confirm 落样本。

    确认语义（原服务 ``confirm``）：软限位/硬边界校验 → 指纹漂移防护（会话期间
    Homography 层变化即拒绝、样本不落盘）→ relative_correction → 异常判定 →
    样本落盘（证据齐备，失败回滚）→ 释放吸盘 → 上升安全高度 → done=True。
    marker 清除、gate 释放与 COMPLETE 收尾由服务在游标推进后完成（顺序逐位一致）。
    """

    id = "manual"  # 与旧 stage 值一致（游标派生 stage 保持前端语义连续）
    label = "人工微调"
    skippable = False

    def __init__(self, deps: PlacementStepDeps):
        self._deps = deps

    async def confirm(self, session: PlacementSession, payload: dict | None = None) -> dict:
        deps = self._deps
        actual = await deps.robot.get_pose()
        session.current_pose = actual
        if session.raw_pose is None or session.layer_fingerprints is None:
            raise PlacementCorrectionError("理论位姿或标定依赖缺失", status_code=409)
        if actual.z < deps.config.z_lower_m:
            raise PlacementCorrectionError(
                f"当前 Z={actual.z:.4f}m 低于软限位 {deps.config.z_lower_m:.4f}m",
                status_code=409,
                reason="soft_limit",
            )
        check_motion_boundary(actual, session.approach_pose)
        current_fingerprints = await asyncio.to_thread(deps.layer_fingerprints)
        if current_fingerprints != session.layer_fingerprints:
            raise PlacementCorrectionError(
                "会话期间 Homography 默认层已变化，请安全取消后重新采样",
                status_code=409,
                reason="homography_changed",
            )
        correction = relative_correction(session.raw_pose, actual)
        current = deps.current_correction()
        translation_difference = math.dist(correction.translation, current.translation)
        rotation_difference = quaternion_angle_deg(correction.quaternion, current.quaternion)
        abnormal = translation_difference > ABNORMAL_TRANSLATION_M or rotation_difference > ABNORMAL_ROTATION_DEG
        sample = PlacementSample.create(
            block_color=session.block_color or "",
            tray_color=session.tray_color or "",
            layer_fingerprints=session.layer_fingerprints,
            raw_pose=session.raw_pose,
            approach_pose=session.approach_pose or actual,
            actual_pose=actual,
            correction=correction,
            abnormal=abnormal,
            active=True,
            evidence={},
        )
        try:
            evidence = await save_evidence(deps.store, sample.id, session.block_image_path, session.tray_image_path)
            evidence["observation"] = {
                "block": session.block_observation,
                "tray": session.tray_observation,
            }
            sample = replace(sample, evidence=evidence)
            await asyncio.to_thread(deps.store.save_sample, sample)
            await asyncio.to_thread(deps.refresh_correction)
        except Exception:
            await asyncio.to_thread(deps.store.delete_sample, sample.id)
            await asyncio.to_thread(deps.refresh_correction)
            raise

        await deps.robot.release()
        if deps.config.release_settle_s > 0:
            await asyncio.sleep(deps.config.release_settle_s)
        if session.hover_z is not None:
            await deps.get_motion().ascend_after_release(replace(actual, z=session.hover_z))
        session.held = False
        session.sample = sample
        return {"ok": True, "done": True, "step": self.id, "sample": sample.to_dict()}

    def view(self, session: PlacementSession) -> dict:
        return {"jog_allowed": True, "skippable": self.skippable}


# 序列即数据（issue #672 期 3 PR-C）：placement 流程的唯一声明——自动抓放 → 人工
# 微调确认，两步均必需（无产物缺省回退路径，不可跳过）。
PLACEMENT_SEQUENCE: tuple[type[CalibrationStep], ...] = (
    AutomaticStep,
    ManualConfirmStep,
)


class PlacementCorrectionService:
    """放置校正深模块（序列引擎形态，issue #672 期 3 PR-C）；REST adapter 只做请求校验和错误转换。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``PLACEMENT_SEQUENCE`` 实例化步骤、锁外驱动 automatic 步；序列推进经
    ``prepare_step`` / ``confirm_step`` / ``skip_step``（旧 confirm 端点已删，
    #672 裁决 2 无兼容期）。旁路操作 start / jog / cancel / continue / end /
    samples 系列不进序列，留在本服务（裁决 3/4）。对外 ``stage`` 字段 = RUNNING
    时游标派生（= 当前步骤 id automatic/manual），否则生命周期值——词表与旧实现
    逐位一致。
    """

    def __init__(
        self,
        *,
        robot,
        vision,
        camera_model_store: CameraModelStore,
        store: PlacementCorrectionStore,
        config: AppConfig,
        motion,
        is_task_busy: Callable[[], bool],
        motion_hub: MotionControlHub | None = None,
        verticality_store=None,
        tool_calibration_store=None,
        logger=None,
        multiview=None,
        stations=None,
    ) -> None:
        self._multiview = multiview
        self._stations = stations
        self._robot = robot
        self._vision = vision
        self._camera_model_store = camera_model_store
        self._store = store
        self._config = config
        self._motion_manager = motion
        self._motion = None
        self._is_task_busy = is_task_busy
        self._motion_hub = motion_hub
        self._verticality_store = verticality_store
        self._tool_calibration_store = tool_calibration_store
        self._logger = logger
        self._cached_correction = RigidCorrection()
        self._cached_fingerprints: dict[str, str] = {}
        self._cached_effective_corrections: tuple[RigidCorrection, ...] = ()
        self._cached_place_height_offset = self._store.load_place_height_offset()
        self._zero_sample_warned = False
        marker = self._store.load_session_marker()
        self._session = PlacementSession(
            lifecycle=PlacementStage.RECOVERY_REQUIRED if marker else PlacementStage.IDLE,
            held=bool(marker and marker.get("held")),
            hold_uncertain=bool(marker),
            step="backend_restarted" if marker else None,
        )
        self._runner: SequenceRunner | None = None
        self._lock = asyncio.Lock()
        self._connected_clients: set[str] = set()
        self._disconnect_task: asyncio.Task | None = None
        self._cancel_requested = asyncio.Event()
        self._automatic_finished = asyncio.Event()
        self._automatic_finished.set()
        if marker and self._motion_hub is not None:
            self._motion_hub.activate("placement")
        if self._motion_hub is not None:
            # 僵持自动释放判据（issue #667 期 4c）：is_active 含 RUNNING 与
            # RECOVERY_REQUIRED（恢复态也是活跃占用），reconcile 不会误放
            self._motion_hub.register_liveness("placement", self.is_active)
        self.refresh_current_correction()

    def layer_fingerprints(self) -> dict[str, str]:
        try:
            return resolve_calibration_fingerprints(
                self._camera_model_store,
                verticality_fingerprint=self._verticality_fingerprint(),
                cup_eccentricity_fingerprint=self._cup_eccentricity_fingerprint(),
            )
        except (LookupError, ValueError) as exc:
            raise PlacementCorrectionError(
                "全局相机模型未标定，视觉解算不允许回退",
                status_code=409,
                reason="homography_not_ready",
            ) from exc

    def _verticality_fingerprint(self) -> str | None:
        """垂直度标定内容指纹（issue #268 失效链）；未注入/未标定返回 None（指纹键缺省）。"""
        if self._verticality_store is None:
            return None
        return self._verticality_store.fingerprint()

    def _cup_eccentricity_fingerprint(self) -> str | None:
        """杯尖偏心内容指纹（issue #735 失效链第三键）；未注入/未测量返回 None（指纹键缺省）。"""
        if self._tool_calibration_store is None:
            return None
        return self._tool_calibration_store.fingerprint()

    def current_correction(self) -> RigidCorrection:
        """正式放置热路径仅读取内存快照，不做磁盘或目录 I/O。"""
        return self._cached_correction

    def place_height_offset(self) -> float:
        """放置高度偏移（ADR 0013）：ΔT_mean 退出后唯一保留的独立 Z 通道。"""
        return self._cached_place_height_offset

    @property
    def z_lower_m(self) -> float:
        """软限位高度（米，公开只读，issue #791）。

        对齐 #781 只读属性先例：消费方（展示/测试）经此属性读取，不直触
        ``self._config`` 内部字段。
        """
        return self._config.z_lower_m

    def refresh_current_correction(self) -> RigidCorrection:
        """基础标定或样本变化后重建原子快照。"""
        self._cached_place_height_offset = self._store.load_place_height_offset()
        try:
            fingerprints = self.layer_fingerprints()
        except PlacementCorrectionError:
            fingerprints = {}
            correction = RigidCorrection()
            effective = []
            has_effective = False
        else:
            samples = self._store.load_samples()
            effective = [
                sample.correction for sample in samples if sample.active and sample.layer_fingerprints == fingerprints
            ]
            correction = mean_correction(effective)
            has_effective = bool(effective)
        self._cached_fingerprints = fingerprints
        self._cached_correction = correction
        self._cached_effective_corrections = tuple(effective)
        if not has_effective and not self._zero_sample_warned and self._logger is not None:
            self._logger.log(
                "placement_correction",
                "identity_correction_active",
                "当前基础标定下没有生效的放置校正样本，正式放置使用单位校正",
                level="warning",
            )
            self._zero_sample_warned = True
        elif has_effective:
            self._zero_sample_warned = False
        return correction

    def is_active(self) -> bool:
        """是否占用共享机械臂；恢复态也保持占用，直至人工确认现场已恢复。"""
        return self._session.lifecycle in (
            PlacementStage.RUNNING,
            PlacementStage.RECOVERY_REQUIRED,
        )

    async def precheck(self, *, scene_confirmed: bool) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        items.append(
            {
                "kind": "vision_backend",
                "ok": self._config.vision_backend == "opencv",
                "reason": None if self._config.vision_backend == "opencv" else "opencv_backend_required",
            }
        )
        try:
            fingerprints = await asyncio.to_thread(self.layer_fingerprints)
            items.extend(
                {"kind": "homography", "scope": key, "ok": True, "fingerprint": value}
                for key, value in fingerprints.items()
            )
        except PlacementCorrectionError as exc:
            items.append({"kind": "homography", "ok": False, "reason": exc.reason})
        items.extend(self._robot.waypoint_readiness([SOURCE_WAYPOINT, TARGET_WAYPOINT]))
        robot_ok, vision_ok = await asyncio.gather(self._robot.probe(), self._vision.probe())
        items.extend(
            (
                {"kind": "robot", "ok": robot_ok, "reason": None if robot_ok else "robot_unavailable"},
                {"kind": "vision", "ok": vision_ok, "reason": None if vision_ok else "vision_unavailable"},
                {
                    "kind": "task_mutex",
                    "ok": not self._is_task_busy(),
                    "reason": "task_busy" if self._is_task_busy() else None,
                },
                {"kind": "scene", "ok": scene_confirmed, "reason": None if scene_confirmed else "scene_unconfirmed"},
            )
        )
        return items

    @logged("placement_correction")
    async def start(self, *, block_color: str, tray_color: str, scene_confirmed: bool) -> dict[str, Any]:
        async with self._lock:
            if self._session.lifecycle is not PlacementStage.IDLE:
                raise PlacementCorrectionError(
                    "请先继续或结束当前放置校正会话", status_code=409, reason="session_not_idle"
                )
            try:
                if self._motion_hub is not None:
                    self._motion_hub.activate("placement")
            except MotionBusyError as exc:
                raise PlacementCorrectionError(str(exc), status_code=409, reason="task_busy") from exc
            # 先占用会话状态再执行含 await 的预检，关闭与任务/标定同时起步的竞态窗口。
            self._session = PlacementSession(
                lifecycle=PlacementStage.RUNNING,
                block_color=block_color,
                tray_color=tray_color,
                step="prechecking",
            )
            self._motion = await self._motion_manager.start_placement()
            self._cancel_requested.clear()
            self._automatic_finished.clear()
            self._runner = SequenceRunner(self._build_sequence())
            try:
                precheck = await self.precheck(scene_confirmed=scene_confirmed)
                failed = [item for item in precheck if not item.get("ok")]
                if failed:
                    raise PlacementCorrectionError(
                        "放置校正预检未通过",
                        status_code=409,
                        reason=str(failed[0].get("reason") or "precheck_failed"),
                    )
                fingerprints = await asyncio.to_thread(self.layer_fingerprints)
                self._session = PlacementSession(
                    lifecycle=PlacementStage.RUNNING,
                    block_color=block_color,
                    tray_color=tray_color,
                    step="locating_block",
                    layer_fingerprints=fingerprints,
                )
                await self._persist_session_marker()  # marker stage = automatic（游标在 automatic 步）
            except BaseException:
                self._session = PlacementSession()
                self._runner = None
                self._motion = None
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("placement")
                self._automatic_finished.set()
                raise
        # 锁外驱动 automatic 步（原 _run_automatic 调用点；取消经 _cancel_requested 协作退出）
        try:
            await self._runner.confirm_step(self._session, "automatic")
            self._session.step = "manual"
            await self._persist_session_marker()  # marker stage = manual（游标已推进），原编排末尾同位
        except Exception as exc:
            self._session.error = str(exc)
            await self._safe_cancel()
            if isinstance(exc, PlacementCorrectionError):
                raise
            raise PlacementCorrectionError(str(exc), status_code=500, reason="automatic_failed") from exc
        finally:
            self._automatic_finished.set()
        return self.session_view()

    def _build_sequence(self) -> tuple[CalibrationStep, ...]:
        """按 PLACEMENT_SEQUENCE 实例化本会话步骤（服务私有经回调注入步骤）。"""
        deps = PlacementStepDeps(
            robot=self._robot,
            vision=self._vision,
            multiview=self._multiview,
            stations=(lambda: self._stations) if self._stations is not None else _default_stations,
            store=self._store,
            config=self._config,
            get_motion=self._require_motion,
            layer_fingerprints=self.layer_fingerprints,
            current_correction=self.current_correction,
            refresh_correction=self.refresh_current_correction,
            persist_marker=self._persist_session_marker,
            raise_if_cancelled=self._raise_if_cancelled,
        )
        return tuple(step_cls(deps) for step_cls in PLACEMENT_SEQUENCE)

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """当前步骤就位（automatic 步由 start 驱动、manual 步 jog 旁路就位，基类缺省无操作）。"""
        async with self._lock:
            self._require_manual()
            try:
                await self._runner.prepare_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise PlacementCorrectionError(str(exc), status_code=409, reason="wrong_stage") from exc
            return self.session_view()

    @logged("placement_correction")
    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """确认推进（manual 步 confirm 落样本）；序列完成时收尾 COMPLETE 并释放占用。

        收尾顺序与原 confirm 逐位一致：样本落盘（步骤内）→ step/lifecycle 置完成 →
        清 marker → 释放 gate → 释放运动快照。
        """
        async with self._lock:
            self._require_manual()
            try:
                result = await self._runner.confirm_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise PlacementCorrectionError(str(exc), status_code=409, reason="wrong_stage") from exc
            if result.get("done") and self._runner.completed:
                self._session.step = "complete"
                self._session.lifecycle = PlacementStage.COMPLETE
                await asyncio.to_thread(self._store.clear_session_marker)
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("placement")
                self._motion = None
            return self.session_view()

    async def skip_step(self, step_id: str) -> dict[str, Any]:
        """跳过当前可选步骤（placement 两步均必需，基类 400 拒绝）。"""
        async with self._lock:
            self._require_manual()
            try:
                await self._runner.skip_step(self._session, step_id)
            except SequenceError as exc:
                raise PlacementCorrectionError(str(exc)) from exc
            return self.session_view()

    # ─── 旁路操作（#672 裁决 3/4：不进序列）───

    @logged("placement_correction")
    async def jog(
        self,
        *,
        axis: str,
        direction: int,
        translation_step_mm: float,
        rotation_step_deg: float,
    ) -> dict[str, Any]:
        async with self._lock:
            session = self._require_manual()
            if direction not in (-1, 1):
                raise PlacementCorrectionError("direction 必须为 -1 或 1")
            current = await self._robot.get_pose()
            if axis in ("x", "y", "z"):
                if translation_step_mm not in TRANSLATION_STEPS_MM:
                    raise PlacementCorrectionError("无效的平移步长")
                delta = direction * translation_step_mm / 1000.0
                offsets = {"x": 0.0, "y": 0.0, "z": 0.0}
                offsets[axis] = delta
                candidate = replace(
                    current,
                    x=current.x + offsets["x"],
                    y=current.y + offsets["y"],
                    z=current.z + offsets["z"],
                )
                check_motion_boundary(candidate, session.approach_pose)
                await self._require_motion().jog_translation(offsets["x"], offsets["y"], offsets["z"])
            elif axis in ("roll", "pitch", "yaw"):
                if rotation_step_deg not in ROTATION_STEPS_DEG:
                    raise PlacementCorrectionError("无效的旋转步长")
                delta_rad = math.radians(direction * rotation_step_deg)
                deltas = {"roll": 0.0, "pitch": 0.0, "yaw": 0.0}
                deltas[axis] = delta_rad
                candidate_q = rpy_to_quaternion(
                    current.rx + deltas["roll"],
                    current.ry + deltas["pitch"],
                    current.rz + deltas["yaw"],
                )
                candidate = replace(current, qw=candidate_q[0], qx=candidate_q[1], qy=candidate_q[2], qz=candidate_q[3])
                check_motion_boundary(candidate, session.approach_pose)
                await self._require_motion().jog_rotation(
                    deltas["roll"],
                    deltas["pitch"],
                    deltas["yaw"],
                )
            else:
                raise PlacementCorrectionError("axis 必须为 x/y/z/roll/pitch/yaw")
            session.current_pose = await self._robot.get_pose()  # 每步均以机器人四元数真值刷新，不在前端累计 RPY
            return self.session_view(session.current_pose)

    @logged("placement_correction")
    async def cancel(self) -> dict[str, Any]:
        # 分流判定在锁内（issue #1045）：获锁时 start 必已建好或已回滚 _runner，
        # 判定无 TOCTOU 空窗——锁外判定会在「RUNNING 已置、_runner 未建」的
        # start_placement 挂起窗口误走安全取消通道，与锁外驱动的自动编排并发
        # （幽灵编排 + 假 marker 残留）。
        async with self._lock:
            cooperative = self._automatic_running()
            if cooperative:
                # 协作取消只置标志，锁外等编排退出（编排路径不取 self._lock，
                # start 收尾 _automatic_finished.set() 唤醒，不长期持锁阻塞旁路端点）。
                self._cancel_requested.set()
            else:
                await self._safe_cancel()
        if cooperative:
            await self._automatic_finished.wait()
        return self.session_view()

    def _automatic_running(self) -> bool:
        """自动编排进行中（游标仍在 automatic 步）——安全取消走协作标志等待原子点退出。"""
        return (
            self._session.lifecycle is PlacementStage.RUNNING
            and self._runner is not None
            and self._runner.current_id == "automatic"
        )

    def _raise_if_cancelled(self) -> None:
        if self._cancel_requested.is_set():
            raise PlacementCorrectionError("自动流程已安全取消", status_code=409, reason="cancelled")

    async def _safe_cancel(self) -> None:
        session = self._session
        holding = session.held or session.hold_uncertain
        try:
            pose = await self._robot.get_pose()
            if session.hover_z is not None and pose.z < session.hover_z:
                await self._require_motion().safe_ascend(replace(pose, z=session.hover_z))
        finally:
            session.lifecycle = PlacementStage.RECOVERY_REQUIRED if holding else PlacementStage.IDLE
            session.step = "cancelled_holding" if holding else "cancelled"
            self._runner = None  # 恢复态不进序列：恢复后新会话从序列头开始（#672 裁决 4）
            if holding:
                await self._persist_session_marker()
            else:
                await asyncio.to_thread(self._store.clear_session_marker)
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("placement")
            self._motion = None

    @logged("placement_correction")
    async def continue_session(self) -> dict[str, Any]:
        if self._session.lifecycle is not PlacementStage.COMPLETE:
            raise PlacementCorrectionError("只有已完成样本后才能继续采集", status_code=409, reason="wrong_stage")
        self._session = PlacementSession()
        self._runner = None
        return await asyncio.to_thread(self.status_view)

    @logged("placement_correction")
    async def end_session(self, *, recovery_confirmed: bool) -> dict[str, Any]:
        if self._session.lifecycle is PlacementStage.RECOVERY_REQUIRED and not recovery_confirmed:
            raise PlacementCorrectionError(
                "需要先确认已人工恢复现场状态",
                status_code=409,
                reason="recovery_confirmation_required",
            )
        if self._session.lifecycle not in (
            PlacementStage.IDLE,
            PlacementStage.COMPLETE,
            PlacementStage.RECOVERY_REQUIRED,
        ):
            raise PlacementCorrectionError("持物运动中请使用安全取消", status_code=409, reason="session_active")
        await asyncio.to_thread(self._store.clear_session_marker)
        self._session = PlacementSession()
        self._runner = None
        if self._motion_hub is not None:
            self._motion_hub.deactivate("placement")
        return await asyncio.to_thread(self.status_view)

    @property
    def disconnect_pending(self) -> bool:
        """宽限收尾定时器是否在排（公开只读，issue #791）。

        消费方（展示/测试）以布尔探针代替直触 ``self._disconnect_task``；
        定时器的取消/清空细节仍在断连三方法内。
        """
        return self._disconnect_task is not None

    def client_connected(self, sid: str) -> None:
        self._connected_clients.add(sid)
        if self._disconnect_task is not None:
            self._disconnect_task.cancel()
            self._disconnect_task = None

    def client_disconnected(self, sid: str, *, grace_seconds: float = 15.0) -> None:
        self._connected_clients.discard(sid)
        if self._connected_clients or self._session.lifecycle is not PlacementStage.RUNNING:
            return
        if self._disconnect_task is not None:
            self._disconnect_task.cancel()
        self._disconnect_task = asyncio.create_task(self._cancel_after_disconnect(grace_seconds))

    async def _cancel_after_disconnect(self, grace_seconds: float) -> None:
        try:
            await asyncio.sleep(grace_seconds)
            if not self._connected_clients and self._session.lifecycle is PlacementStage.RUNNING:
                await self.cancel()
        except asyncio.CancelledError:
            return
        finally:
            self._disconnect_task = None

    async def _persist_session_marker(self) -> None:
        marker = {
            "stage": self._stage_value(),
            "held": self._session.held or self._session.hold_uncertain,
            "block_color": self._session.block_color,
            "tray_color": self._session.tray_color,
        }
        await asyncio.to_thread(self._store.save_session_marker, marker)

    @logged("placement_correction")
    async def set_approach_margin(self, value_mm: float) -> dict[str, Any]:
        async with self._lock:
            self._reject_active_mutation("修改微调起始余量")
            await asyncio.to_thread(self._store.save_settings, approach_margin_mm=value_mm)
            return await asyncio.to_thread(self.status_view)

    @logged("placement_correction")
    async def set_sample_activation(self, sample_id: str, *, active: bool) -> PlacementSample:
        async with self._lock:
            self._reject_active_mutation("切换样本状态")
            sample = await asyncio.to_thread(self._sample, sample_id)
            current_fingerprints = await asyncio.to_thread(self.layer_fingerprints)
            if sample.layer_fingerprints != current_fingerprints:
                raise PlacementCorrectionError(
                    "基础标定已变更，旧样本不能重新启用", status_code=409, reason="stale_sample"
                )
            updated = replace(sample, active=active)
            try:
                await asyncio.to_thread(self._store.replace_sample, updated)
                await asyncio.to_thread(self.refresh_current_correction)
            except Exception:
                await asyncio.to_thread(self._store.replace_sample, sample)
                await asyncio.to_thread(self.refresh_current_correction)
                raise
            return updated

    @logged("placement_correction")
    async def delete_sample(self, sample_id: str, *, confirmed: bool) -> None:
        async with self._lock:
            if not confirmed:
                raise PlacementCorrectionError(
                    "永久删除样本需要二次确认", status_code=409, reason="confirmation_required"
                )
            self._reject_active_mutation("删除样本")
            if not await asyncio.to_thread(self._store.delete_sample, sample_id):
                raise PlacementCorrectionError("放置校正样本不存在", status_code=404, reason="sample_not_found")
            await asyncio.to_thread(self.refresh_current_correction)

    def _reject_active_mutation(self, action: str) -> None:
        if self._session.lifecycle is PlacementStage.RUNNING:
            raise PlacementCorrectionError(
                f"持物会话中不能{action}",
                status_code=409,
                reason="session_active",
            )

    def _sample(self, sample_id: str) -> PlacementSample:
        found = next((sample for sample in self._store.load_samples() if sample.id == sample_id), None)
        if found is None:
            raise PlacementCorrectionError("放置校正样本不存在", status_code=404, reason="sample_not_found")
        return found

    def _require_manual(self) -> PlacementSession:
        """manual 步活跃守卫（原「当前不在等待人工微调阶段」口径）：游标在 manual 步。"""
        if (
            self._session.lifecycle is not PlacementStage.RUNNING
            or self._runner is None
            or self._runner.current_id != "manual"
        ):
            raise PlacementCorrectionError("当前不在等待人工微调阶段", status_code=409, reason="wrong_stage")
        return self._session

    def _require_motion(self):
        if self._motion is None:
            raise PlacementCorrectionError("放置校正运动快照缺失", status_code=409, reason="motion_unavailable")
        return self._motion

    def _stage_value(self) -> str:
        """对外 stage 字段：序列进行中 = 游标派生（当前步骤 id），否则生命周期值。"""
        if self._session.lifecycle is PlacementStage.RUNNING and self._runner is not None:
            return self._runner.current_id or "done"
        return self._session.lifecycle.value

    def session_view(self, current_pose: RobotPose | None = None) -> dict[str, Any]:
        return self._aggregate(
            build_session_view(
                self._session,
                current_pose=current_pose,
                cached_correction=self._cached_correction,
                cached_effective_corrections=self._cached_effective_corrections,
                stage=self._stage_value(),
            )
        )

    def status_view(self) -> dict[str, Any]:
        try:
            fingerprints = self.layer_fingerprints()
        except PlacementCorrectionError:
            fingerprints = {}
        view = build_status_view(
            self._session,
            cached_correction=self._cached_correction,
            cached_effective_corrections=self._cached_effective_corrections,
            fingerprints=fingerprints,
            samples=self._store.load_samples(),
            settings=self._store.load_settings(),
            stage=self._stage_value(),
        )
        self._aggregate(view["session"])
        return view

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


def build_session_view(
    session: PlacementSession,
    *,
    current_pose: RobotPose | None,
    cached_correction: RigidCorrection,
    cached_effective_corrections: tuple[RigidCorrection, ...],
    stage: str,
) -> dict[str, Any]:
    """放置校正会话视图组装纯函数（issue #423）：输入会话状态 + 校正缓存快照 +
    游标派生 stage（序列相位由服务注入，不落会话字段），输出展示 dict；字段契约
    与领域计算（相对校正/边界余量/异常阈值/预测均值）逐位不变
    （PlacementCorrectionView.vue 消费清单与 gui 契约测试锁定）。"""
    live = RigidCorrection()
    if session.raw_pose is not None:
        pose = current_pose or session.current_pose or session.approach_pose
        if pose is not None:
            live = relative_correction(session.raw_pose, pose)
    manual_motion = RigidCorrection()
    pose = current_pose or session.current_pose
    if session.approach_pose is not None and pose is not None:
        manual_motion = relative_correction(session.approach_pose, pose)
    translation_difference = math.dist(live.translation, cached_correction.translation)
    rotation_difference = quaternion_angle_deg(live.quaternion, cached_correction.quaternion)
    abnormal_now = translation_difference > ABNORMAL_TRANSLATION_M or rotation_difference > ABNORMAL_ROTATION_DEG
    predicted = (
        mean_correction([*cached_effective_corrections, live]) if session.raw_pose is not None else cached_correction
    )
    return {
        "stage": stage,
        "step": session.step,
        "block_color": session.block_color,
        "tray_color": session.tray_color,
        "held": session.held or session.hold_uncertain,
        "raw_pose": _pose_dict(session.raw_pose),
        "approach_pose": _pose_dict(session.approach_pose),
        "live_correction": _correction_dict(live),
        "manual_motion": _correction_dict(manual_motion),
        "boundary_remaining": {
            "translation_mm": max(0.0, MOTION_TRANSLATION_LIMIT_M * 1000.0 - manual_motion.distance_m * 1000.0),
            "rotation_deg": max(0.0, MOTION_ROTATION_LIMIT_DEG - manual_motion.angle_deg),
        },
        "abnormal_now": abnormal_now,
        "predicted_correction": _correction_dict(predicted),
        "sample": session.sample.to_dict() if session.sample else None,
        "error": session.error,
    }


def build_status_view(
    session: PlacementSession,
    *,
    cached_correction: RigidCorrection,
    cached_effective_corrections: tuple[RigidCorrection, ...],
    fingerprints: dict[str, str],
    samples: list[PlacementSample],
    settings: dict[str, Any],
    stage: str,
) -> dict[str, Any]:
    """放置校正状态页视图组装纯函数（issue #423）：输入会话状态 + 校正缓存快照 +
    样本/设置快照（I/O 由服务方法完成后注入）+ 游标派生 stage，输出展示 dict。

    生效校正读内存快照（issue #399 收口，语义变化已确认）：不绕过缓存现算，
    磁盘被外部手改时页面要等 refresh（confirm/启停样本/删除/层发布/迁移/垂直度变更）
    才看到新值；refresh 时机由 refresh_current_correction 的既有调用点保证。"""
    assembled = []
    for sample in samples:
        data = sample.to_dict()
        data["calibration_valid"] = sample.layer_fingerprints == fingerprints
        data["effective"] = bool(sample.active and data["calibration_valid"])
        assembled.append(data)
    return {
        "session": build_session_view(
            session,
            current_pose=None,
            cached_correction=cached_correction,
            cached_effective_corrections=cached_effective_corrections,
            stage=stage,
        ),
        "settings": settings,
        "layer_fingerprints": fingerprints,
        "samples": assembled,
        "current_correction": _correction_dict(cached_correction),
        "uncalibrated_warning": not any(item["effective"] for item in assembled),
        "translation_steps_mm": TRANSLATION_STEPS_MM,
        "rotation_steps_deg": ROTATION_STEPS_DEG,
    }


__all__ = [
    "ABNORMAL_ROTATION_DEG",
    "ABNORMAL_TRANSLATION_M",
    "AutomaticStep",
    "MOTION_ROTATION_LIMIT_DEG",
    "MOTION_TRANSLATION_LIMIT_M",
    "ManualConfirmStep",
    "PLACEMENT_SEQUENCE",
    "PlacementCorrectionError",
    "PlacementCorrectionService",
    "PlacementSession",
    "PlacementStage",
    "PlacementStepDeps",
    "ROTATION_STEPS_DEG",
    "TRANSLATION_STEPS_MM",
    "build_session_view",
    "build_status_view",
    "check_motion_boundary",
    "observation_evidence",
    "run_automatic_flow",
    "save_evidence",
]
