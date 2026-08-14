"""放置校正会话服务：自动抓放、人工六自由度点动、安全确认与样本管理。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import shutil
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from embodied_agent.calibration.homography_catalog import HomographyCatalog
from embodied_agent.calibration.placement import (
    PlacementCorrectionStore,
    PlacementSample,
    RigidCorrection,
    apply_correction,
    mean_correction,
    relative_correction,
    resolve_layer_fingerprints,
)
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.operation_gate import RobotOperationBusyError, RobotOperationGate
from embodied_agent.robot.pose import RobotPose, quaternion_angle_deg, quaternion_to_rpy, rpy_to_quaternion

SOURCE_WAYPOINT = "source_area_obs"
TARGET_WAYPOINT = "target_area_obs"
TRANSLATION_STEPS_MM = (0.1, 0.5, 1.0, 2.0, 5.0, 10.0)
ROTATION_STEPS_DEG = (0.1, 0.5, 1.0, 2.0, 5.0)
MOTION_TRANSLATION_LIMIT_M = 0.03
MOTION_ROTATION_LIMIT_DEG = 15.0
ABNORMAL_TRANSLATION_M = 0.01
ABNORMAL_ROTATION_DEG = 5.0


class PlacementStage(Enum):
    IDLE = "idle"
    AUTOMATIC = "automatic"
    MANUAL = "manual"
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
    stage: PlacementStage = PlacementStage.IDLE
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


class PlacementCorrectionService:
    """放置校正深模块；REST adapter 只做请求校验和错误转换。"""

    def __init__(
        self,
        *,
        robot,
        vision,
        catalog: HomographyCatalog,
        store: PlacementCorrectionStore,
        config: AppConfig,
        motion,
        is_task_busy: Callable[[], bool],
        operation_gate: RobotOperationGate | None = None,
        verticality_store=None,
        logger=None,
    ) -> None:
        self._robot = robot
        self._vision = vision
        self._catalog = catalog
        self._store = store
        self._config = config
        self._motion_manager = motion
        self._motion = None
        self._is_task_busy = is_task_busy
        self._operation_gate = operation_gate
        self._verticality_store = verticality_store
        self._logger = logger
        self._cached_correction = RigidCorrection()
        self._cached_fingerprints: dict[str, str] = {}
        self._cached_effective_corrections: tuple[RigidCorrection, ...] = ()
        self._cached_place_height_offset = self._store.load_place_height_offset()
        self._zero_sample_warned = False
        marker = self._store.load_session_marker()
        self._session = PlacementSession(
            stage=PlacementStage.RECOVERY_REQUIRED if marker else PlacementStage.IDLE,
            held=bool(marker and marker.get("held")),
            hold_uncertain=bool(marker),
            step="backend_restarted" if marker else None,
        )
        self._lock = asyncio.Lock()
        self._connected_clients: set[str] = set()
        self._disconnect_task: asyncio.Task | None = None
        self._cancel_requested = asyncio.Event()
        self._automatic_finished = asyncio.Event()
        self._automatic_finished.set()
        if marker and self._operation_gate is not None:
            self._operation_gate.acquire("placement")
        self.refresh_current_correction()

    def layer_fingerprints(self) -> dict[str, str]:
        try:
            return resolve_layer_fingerprints(
                self._catalog,
                SOURCE_WAYPOINT,
                TARGET_WAYPOINT,
                verticality_fingerprint=self._verticality_fingerprint(),
            )
        except (LookupError, ValueError) as exc:
            raise PlacementCorrectionError(
                "三类默认 N 点标定未全部就绪，且 Homography 不允许回退",
                status_code=409,
                reason="homography_not_ready",
            ) from exc

    def _verticality_fingerprint(self) -> str | None:
        """垂直度标定内容指纹（issue #268 失效链）；未注入/未标定返回 None（指纹键缺省）。"""
        if self._verticality_store is None:
            return None
        return self._verticality_store.fingerprint()

    def current_correction(self) -> RigidCorrection:
        """正式放置热路径仅读取内存快照，不做磁盘或目录 I/O。"""
        return self._cached_correction

    def place_height_offset(self) -> float:
        """放置高度偏移（ADR 0013）：ΔT_mean 退出后唯一保留的独立 Z 通道。"""
        return self._cached_place_height_offset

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
        return self._session.stage in (
            PlacementStage.AUTOMATIC,
            PlacementStage.MANUAL,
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
            if self._session.stage is not PlacementStage.IDLE:
                raise PlacementCorrectionError(
                    "请先继续或结束当前放置校正会话", status_code=409, reason="session_not_idle"
                )
            try:
                if self._operation_gate is not None:
                    self._operation_gate.acquire("placement")
            except RobotOperationBusyError as exc:
                raise PlacementCorrectionError(str(exc), status_code=409, reason="task_busy") from exc
            # 先占用会话状态再执行含 await 的预检，关闭与任务/标定同时起步的竞态窗口。
            self._session = PlacementSession(
                stage=PlacementStage.AUTOMATIC,
                block_color=block_color,
                tray_color=tray_color,
                step="prechecking",
            )
            self._motion = await self._motion_manager.start_placement()
            self._cancel_requested.clear()
            self._automatic_finished.clear()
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
            except BaseException:
                self._session = PlacementSession()
                self._motion = None
                if self._operation_gate is not None:
                    self._operation_gate.release("placement")
                self._automatic_finished.set()
                raise
            self._session = PlacementSession(
                stage=PlacementStage.AUTOMATIC,
                block_color=block_color,
                tray_color=tray_color,
                step="locating_block",
                layer_fingerprints=fingerprints,
            )
            await self._persist_session_marker()
        try:
            await self._run_automatic()
        except Exception as exc:
            self._session.error = str(exc)
            await self._safe_cancel()
            if isinstance(exc, PlacementCorrectionError):
                raise
            raise PlacementCorrectionError(str(exc), status_code=500, reason="automatic_failed") from exc
        finally:
            self._automatic_finished.set()
        return self.session_view()

    async def _run_automatic(self) -> None:
        session = self._session
        self._raise_if_cancelled()
        motion = self._require_motion()
        await motion.move_to_source_observation()
        self._raise_if_cancelled()
        source_pose = await self._robot.get_pose()
        block_result = await self._vision.find_block_detailed(
            session.block_color,
            source_pose,
            waypoint=SOURCE_WAYPOINT,
        )
        if block_result.selected is None:
            raise PlacementCorrectionError("源区未识别到指定颜色物块", status_code=404, reason="block_not_found")
        self._raise_if_cancelled()
        session.block_image_path = block_result.image_path
        session.block_observation = self._observation_evidence(block_result)
        session.step = "picking"
        pick_target = block_result.selected.to_pick_target()
        # pick_at 内部包含下降、吸取、抬升；在调用前记录源区安全高度，确保任一子步骤异常时仍可先垂直抬升。
        session.hover_z = pick_target.z + self._config.hover_clearance
        session.current_pose = source_pose
        session.hold_uncertain = True
        await self._persist_session_marker()
        await motion.pick_block(pick_target)
        session.held = True
        session.hold_uncertain = False
        await self._persist_session_marker()
        self._raise_if_cancelled()

        session.step = "locating_tray"
        await motion.move_to_target_observation()
        self._raise_if_cancelled()
        target_pose = await self._robot.get_pose()
        tray_result = await self._vision.find_tray_detailed(
            session.tray_color,
            target_pose,
            waypoint=TARGET_WAYPOINT,
        )
        if tray_result.selected is None:
            raise PlacementCorrectionError("目标区未识别到指定颜色托盘", status_code=404, reason="tray_not_found")
        self._raise_if_cancelled()
        session.tray_image_path = tray_result.image_path
        session.tray_observation = self._observation_evidence(tray_result)
        raw_pose = self._robot.compute_raw_place_target(tray_result.selected.to_place_target())
        corrected = apply_correction(raw_pose, self.current_correction())
        margin_m = (await asyncio.to_thread(self._store.load_settings))["approach_margin_mm"] / 1000.0
        hover = replace(corrected, z=corrected.z + self._config.hover_clearance)
        approach = replace(corrected, z=corrected.z + margin_m)
        session.raw_pose = raw_pose
        session.approach_pose = approach
        session.current_pose = hover
        session.hover_z = hover.z
        session.step = "approaching"
        await motion.move_to_place_hover(hover)
        self._raise_if_cancelled()
        await motion.move_near_tray(approach)
        self._raise_if_cancelled()
        session.current_pose = approach
        session.stage = PlacementStage.MANUAL
        session.step = "manual"
        await self._persist_session_marker()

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
                self._check_motion_boundary(candidate, session.approach_pose)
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
                self._check_motion_boundary(candidate, session.approach_pose)
                await self._require_motion().jog_rotation(
                    deltas["roll"],
                    deltas["pitch"],
                    deltas["yaw"],
                )
            else:
                raise PlacementCorrectionError("axis 必须为 x/y/z/roll/pitch/yaw")
            session.current_pose = await self._robot.get_pose()  # 每步均以机器人四元数真值刷新，不在前端累计 RPY
            return self.session_view(session.current_pose)

    @staticmethod
    def _check_motion_boundary(candidate: RobotPose, approach: RobotPose | None) -> None:
        if approach is None:
            raise PlacementCorrectionError("微调起始位缺失", status_code=409)
        distance = math.dist((candidate.x, candidate.y, candidate.z), (approach.x, approach.y, approach.z))
        angle = quaternion_angle_deg(candidate.quaternion, approach.quaternion)
        if distance > MOTION_TRANSLATION_LIMIT_M + 1e-12 or angle > MOTION_ROTATION_LIMIT_DEG + 1e-9:
            raise PlacementCorrectionError("拟执行点动超过 30mm/15° 会话硬边界", status_code=409, reason="motion_limit")

    @logged("placement_correction")
    async def confirm(self) -> dict[str, Any]:
        async with self._lock:
            session = self._require_manual()
            actual = await self._robot.get_pose()
            session.current_pose = actual
            if session.raw_pose is None or session.layer_fingerprints is None:
                raise PlacementCorrectionError("理论位姿或标定依赖缺失", status_code=409)
            if actual.z < self._config.z_lower_m:
                raise PlacementCorrectionError(
                    f"当前 Z={actual.z:.4f}m 低于软限位 {self._config.z_lower_m:.4f}m",
                    status_code=409,
                    reason="soft_limit",
                )
            self._check_motion_boundary(actual, session.approach_pose)
            current_fingerprints = await asyncio.to_thread(self.layer_fingerprints)
            if current_fingerprints != session.layer_fingerprints:
                raise PlacementCorrectionError(
                    "会话期间 Homography 默认层已变化，请安全取消后重新采样",
                    status_code=409,
                    reason="homography_changed",
                )
            correction = relative_correction(session.raw_pose, actual)
            current = self.current_correction()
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
                evidence = await self._save_evidence(sample.id, session.block_image_path, session.tray_image_path)
                evidence["observation"] = {
                    "block": session.block_observation,
                    "tray": session.tray_observation,
                }
                sample = replace(sample, evidence=evidence)
                await asyncio.to_thread(self._store.save_sample, sample)
                await asyncio.to_thread(self.refresh_current_correction)
            except Exception:
                await asyncio.to_thread(self._store.delete_sample, sample.id)
                await asyncio.to_thread(self.refresh_current_correction)
                raise

            await self._robot.release()
            if self._config.release_settle_s > 0:
                await asyncio.sleep(self._config.release_settle_s)
            if session.hover_z is not None:
                await self._require_motion().ascend_after_release(replace(actual, z=session.hover_z))
            session.held = False
            session.sample = sample
            session.stage = PlacementStage.COMPLETE
            session.step = "complete"
            await asyncio.to_thread(self._store.clear_session_marker)
            if self._operation_gate is not None:
                self._operation_gate.release("placement")
            self._motion = None
            return self.session_view()

    async def _save_evidence(
        self, sample_id: str, block_image_path: str | None, tray_image_path: str | None
    ) -> dict[str, dict[str, str]]:
        def _copy(kind: str, source_text: str) -> tuple[str, dict[str, str]]:
            source = Path(source_text)
            if not source.is_file():
                raise FileNotFoundError(f"校正证据图不存在: {source}")
            destination = self._store.evidence_dir / f"{sample_id}_{kind}{source.suffix.lower()}"
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            return kind, {"path": destination.relative_to(self._store.root).as_posix(), "sha256": digest}

        if not block_image_path or not tray_image_path:
            raise ValueError("源区物块与目标区托盘识别证据必须齐全")
        entries = await asyncio.gather(
            asyncio.to_thread(_copy, "block", block_image_path),
            asyncio.to_thread(_copy, "tray", tray_image_path),
        )
        return dict(entries)

    @staticmethod
    def _observation_evidence(result) -> dict[str, Any]:
        selected = result.selected
        selected_candidate = next((candidate for candidate in result.candidates if candidate.selected), None)
        return {
            "layer": result.layer,
            "purpose": result.purpose,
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

    @logged("placement_correction")
    async def cancel(self) -> dict[str, Any]:
        if self._session.stage is PlacementStage.AUTOMATIC:
            self._cancel_requested.set()
            await self._automatic_finished.wait()
            return self.session_view()
        async with self._lock:
            await self._safe_cancel()
            return self.session_view()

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
            session.stage = PlacementStage.RECOVERY_REQUIRED if holding else PlacementStage.IDLE
            session.step = "cancelled_holding" if holding else "cancelled"
            if holding:
                await self._persist_session_marker()
            else:
                await asyncio.to_thread(self._store.clear_session_marker)
                if self._operation_gate is not None:
                    self._operation_gate.release("placement")
            self._motion = None

    @logged("placement_correction")
    async def continue_session(self) -> dict[str, Any]:
        if self._session.stage is not PlacementStage.COMPLETE:
            raise PlacementCorrectionError("只有已完成样本后才能继续采集", status_code=409, reason="wrong_stage")
        self._session = PlacementSession()
        return await asyncio.to_thread(self.status_view)

    @logged("placement_correction")
    async def end_session(self, *, recovery_confirmed: bool) -> dict[str, Any]:
        if self._session.stage is PlacementStage.RECOVERY_REQUIRED and not recovery_confirmed:
            raise PlacementCorrectionError(
                "需要先确认已人工恢复现场状态",
                status_code=409,
                reason="recovery_confirmation_required",
            )
        if self._session.stage not in (PlacementStage.IDLE, PlacementStage.COMPLETE, PlacementStage.RECOVERY_REQUIRED):
            raise PlacementCorrectionError("持物运动中请使用安全取消", status_code=409, reason="session_active")
        await asyncio.to_thread(self._store.clear_session_marker)
        self._session = PlacementSession()
        if self._operation_gate is not None:
            self._operation_gate.release("placement")
        return await asyncio.to_thread(self.status_view)

    def client_connected(self, sid: str) -> None:
        self._connected_clients.add(sid)
        if self._disconnect_task is not None:
            self._disconnect_task.cancel()
            self._disconnect_task = None

    def client_disconnected(self, sid: str, *, grace_seconds: float = 15.0) -> None:
        self._connected_clients.discard(sid)
        if self._connected_clients or self._session.stage not in (PlacementStage.AUTOMATIC, PlacementStage.MANUAL):
            return
        if self._disconnect_task is not None:
            self._disconnect_task.cancel()
        self._disconnect_task = asyncio.create_task(self._cancel_after_disconnect(grace_seconds))

    async def _cancel_after_disconnect(self, grace_seconds: float) -> None:
        try:
            await asyncio.sleep(grace_seconds)
            if not self._connected_clients and self._session.stage in (PlacementStage.AUTOMATIC, PlacementStage.MANUAL):
                await self.cancel()
        except asyncio.CancelledError:
            return
        finally:
            self._disconnect_task = None

    async def _persist_session_marker(self) -> None:
        marker = {
            "stage": self._session.stage.value,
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
        if self._session.stage in (PlacementStage.AUTOMATIC, PlacementStage.MANUAL):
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
        if self._session.stage is not PlacementStage.MANUAL:
            raise PlacementCorrectionError("当前不在等待人工微调阶段", status_code=409, reason="wrong_stage")
        return self._session

    def _require_motion(self):
        if self._motion is None:
            raise PlacementCorrectionError("放置校正运动快照缺失", status_code=409, reason="motion_unavailable")
        return self._motion

    def session_view(self, current_pose: RobotPose | None = None) -> dict[str, Any]:
        return build_session_view(
            self._session,
            current_pose=current_pose,
            cached_correction=self._cached_correction,
            cached_effective_corrections=self._cached_effective_corrections,
        )

    def status_view(self) -> dict[str, Any]:
        try:
            fingerprints = self.layer_fingerprints()
        except PlacementCorrectionError:
            fingerprints = {}
        return build_status_view(
            self._session,
            cached_correction=self._cached_correction,
            cached_effective_corrections=self._cached_effective_corrections,
            fingerprints=fingerprints,
            samples=self._store.load_samples(),
            settings=self._store.load_settings(),
        )


def build_session_view(
    session: PlacementSession,
    *,
    current_pose: RobotPose | None,
    cached_correction: RigidCorrection,
    cached_effective_corrections: tuple[RigidCorrection, ...],
) -> dict[str, Any]:
    """放置校正会话视图组装纯函数（issue #423）：输入会话状态 + 校正缓存快照，
    输出展示 dict；字段契约与领域计算（相对校正/边界余量/异常阈值/预测均值）
    逐位不变（PlacementCorrectionView.vue 消费清单与 gui 契约测试锁定）。"""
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
        "stage": session.stage.value,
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
) -> dict[str, Any]:
    """放置校正状态页视图组装纯函数（issue #423）：输入会话状态 + 校正缓存快照 +
    样本/设置快照（I/O 由服务方法完成后注入），输出展示 dict。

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
    "PlacementCorrectionError",
    "PlacementCorrectionService",
    "PlacementSession",
    "PlacementStage",
    "build_session_view",
    "build_status_view",
]
