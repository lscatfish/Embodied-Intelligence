# SPDX-License-Identifier: Apache-2.0
"""多目高度测量服务（issue #1332 / ADR 0030，#1360 入口改为 canonical instance）。

按候选观察位完成同一物块的默认双目/条件多目观测，输出逐实例高度测量与
不可覆盖证据。核心规则（全部来自 Issue #1332 已确认决议，不得偏离）：

- 默认两光心双目：粗拍 → 光心归中精拍，两帧基线、残差与状态检查正常即
  直接形成可执行高度；基线不足、残差偏大、遮挡/移动风险或结果不一致时
  追加观察位（条件多目）。
- 每帧绑定曝光时刻附近的实测法兰位姿（运动停止稳定后再拍），不用命令
  目标位姿；顶面中心是主对应点，中心不可靠的帧无效。
- 同一静止窗口内全部有效中心观测联合求解一个世界系三维点（禁止帧对
  平均）；静止性超限（X/Y/非等价方向）即整组作废。
- **只测量，不拥有身份（#1340-H3 / #1360）**：实例身份由调用方以
  ``measure_instance(instance=...)`` 传入（agent 观察域发布的 canonical
  instance），本模块内不生成、不更换实例 ID；入参类型是 vision 侧定义的窄
  ``MeasurableInstance`` 协议（只含测量消费的只读字段，agent 的
  ``BlockObservation`` 与本模块 ``CalibrationInstance`` 结构均满足）——
  vision 不反向依赖 agent，维持单向依赖缝；静止检查不通过、身份不确定
  或物块被移动时立即返回 ``status=inconsistent`` 的结构化结果，由调用方
  触发观察链重观测并重新取得实例，不在本模块内偷偷换身份继续测量。
- 失败次数是单物块会话内的累计异常计数（成功帧不清零），达到上限才
  判定该物块失败并转入下一处理对象；耗时只落证据，不作为失败判据，
  无任何 wall-clock 超时兜底。
- 不退回单目估高、样例高度、全局平均或历史高度（本服务结构上无此路径）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import numpy as np

from embodied_agent.camera.model import (
    GlobalCameraModel,
    Ray3D,
    TriangulationError,
    TriangulationResult,
    triangulate_rays,
)
from embodied_agent.motion.optical_centering import centered_capture_pose_from_observation
from embodied_agent.vision.models import (
    BlockFrameDetections,
    BlockMeasurement,
    BlockObservationFrame,
    ColorCandidate,
    HeightQuality,
)
from robot_protocol.colors import to_en, to_zh
from robot_protocol.pose import RobotPose


class MeasurableInstance(Protocol):
    """多目可测量实例的窄协议缝（#1360 入口契约）。

    只声明测量链路实际消费的只读字段：instance_id（测量请求唯一身份与身份容器，
    本模块不生成不更换）/ color（英文色名）/ size_mm / center_xy_m（位置提示）。
    agent 观察域发布的 ``BlockObservation`` 与本模块的 ``CalibrationInstance``
    结构均满足本协议（鸭子兼容，字段子集一致）——vision 侧不反向 import agent
    具体类型，维持「agent → vision 单向依赖」（agent/AGENTS.md observation 条目）。
    """

    instance_id: str
    color: str  # 英文色名（RED/ORANGE/...）
    size_mm: float
    center_xy_m: tuple[float, float] | None


class MultiViewMeasurementError(RuntimeError):
    """多目测量前置缺失（模型未发布等）：该停就停，不静默降级。"""


class HeightFailureReason(str, Enum):
    """单次异常原因（issue #1332：异常累计达到上限才判定物块失败）。"""

    MISS = "miss"  # 漏检（窗口有帧时同时触发连续性重置）
    IDENTITY_UNCERTAIN = "identity_uncertain"  # 多候选不唯一/关联失败
    BASELINE_INSUFFICIENT = "baseline_insufficient"  # 有效横向基线/视差不足
    STATIC_CHECK_FAILED = "static_check_failed"  # 静止性检查不通过（物块被移动/旋转）
    QUALITY_BELOW_GATE = "quality_below_gate"  # 三角化质量不达标（残差/条件数/重投影）
    CAPTURE_FAILED = "capture_failed"  # 相机采集层失败（明确归因采集层，保留轨迹）


class ResetReason(str, Enum):
    """多目连续性中断原因：清空全部观测并从粗拍重新开始。"""

    MISS_WITH_TRACK = "miss_with_track"  # 窗口有轨迹时的漏检（无法证明物块未被移动）
    CENTER_UNRELIABLE = "center_unreliable"  # 中心不可靠/精拍丢目标
    IDENTITY_UNCERTAIN = "identity_uncertain"  # 身份不确定
    STATIC_CHECK_FAILED = "static_check_failed"  # 世界系状态变化


@dataclass(frozen=True)
class StaticCheckResult:
    """静止检查结论：新帧与共同世界系三维轨迹的一致性。"""

    passed: bool
    xy_deviation_mm: float
    angle_deviation_deg: float | None
    reason: str = ""


@dataclass(frozen=True)
class CalibrationInstance:
    """临时校准测量请求实例值对象（#1340 §5：非任务调用者显式创建后再测）。

    放置校正/补偿等非任务调用者用它在测量请求里携带身份容器与位置提示
    （instance_id 由调用方会话级派生，本模块不生成身份）。与 agent 观察域
    发布的 ``BlockObservation`` 共用同一字段子集（结构满足
    ``MeasurableInstance`` 协议），可无缝替换为 canonical 实例。
    """

    instance_id: str
    color: str  # 英文色名（RED/ORANGE/...）
    size_mm: float
    center_xy_m: tuple[float, float] | None = None  # 测量请求位置提示（无先验 None）


class MainOnlyStationProvider:
    """仅主观察位的站位提供者（多目测量依赖的缺省回退）。

    未注入完整 StationProvider 的调用方（补偿/教学测试边界）使用：stations
    序列只有主观察位一项。公共实现收敛在 vision 层（multiview 消费端口），
    避免各调用方复制。
    """

    def __init__(self, waypoint: str):
        self._waypoint = waypoint

    def stations(self, area: str) -> list:
        return [_NamedStation(self._waypoint)]


class _NamedStation:
    """最小站位形态（waypoint 名即可驱动多目换位）。"""

    def __init__(self, waypoint: str):
        self.waypoint = waypoint


class TaskMotionMultiviewAdapter:
    """把任务/补偿会话的 motion flow（Task2Motion 等）适配到多目运动端口。

    duck 适配（无类型依赖）：``goto_station`` 按构造区选源区/目标区采样动作，
    ``move_centered`` 走归中微移语义，``station_pose`` 经 robot 的点位查询。
    PlacementMotion 需先具备 ``sample_block_station``/``move_centered_observation``
    两个同名方法（放置校正教学轮迁移，见 motion/flows/placement.py）。
    """

    def __init__(self, motion, robot, *, area: str):
        self._motion = motion
        self._robot = robot
        self._area = area

    def station_pose(self, waypoint: str) -> RobotPose | None:
        getter = getattr(self._robot, "waypoint_pose", None)
        return getter(waypoint) if getter is not None else None

    async def goto_station(self, waypoint: str) -> None:
        if self._area == "target":
            await self._motion.sample_target_prior(waypoint)
        else:
            await self._motion.sample_source_prior(waypoint)

    async def move_centered(self, pose: RobotPose, *, area: str) -> None:
        """归中微移。area 形参仅为对齐多目运动端口；实际区取构造区
        （同一测量会话不跨区）。"""
        await self._motion.move_to_centered_observation(pose, area=self._area)


def _camera_center_mm(model: GlobalCameraModel, pose: RobotPose) -> np.ndarray:
    """该拍摄位姿下的相机光心（接触高度坐标世界系，mm）——任意像素射线的原点。"""
    return model.pixel_ray_for_contact(pose, (model.principal_u, model.principal_v)).origin_mm


@dataclass
class _MultiviewWindow:
    """单物块测量会话的多目静止窗口（连续性无法证明即整组作废）。

    instance_id 是请求实例身份（canonical instance），窗口生命周期内固定——
    本模块只测量，不生成/更换身份（#1360）。
    """

    instance_id: str = ""
    frames: list[BlockObservationFrame] = field(default_factory=list)
    failure_count: int = 0
    discarded_frame_count: int = 0
    track_point_mm: np.ndarray | None = None
    triangulation: TriangulationResult | None = None
    gate_reason: HeightFailureReason | None = None  # 本轮质量闸主导原因（序列耗尽时计一次）
    inconsistent_reason: ResetReason | None = None  # 连续性无法证明：整组作废待调用方重观测

    def reset(self) -> None:
        """清空全部观测（连续性中断）；失败计数与剔除计数是会话累计，不清零。

        instance_id 是请求实例身份，不随窗口重置改变。
        """
        self.frames = []
        self.track_point_mm = None
        self.triangulation = None
        self.gate_reason = None
        self.inconsistent_reason = None


class _EvidenceSession:
    """一次测量的不可覆盖证据（JSON Lines 追加写，只增不改）。"""

    def __init__(self, root: Path, *, color: str, size_mm: float):
        self._root = root
        self._meta = {"color": color, "size_mm": size_mm, "started_at": _now_iso()}
        self._lines: list[dict] = []
        self._instance_id = ""
        self._counter = 0

    def _append(self, kind: str, payload: dict) -> str:
        self._counter += 1
        evidence_id = f"{self._instance_id or 'session'}-{self._counter:04d}"
        self._lines.append({"id": evidence_id, "kind": kind, "at": _now_iso(), **payload})
        return evidence_id

    def flush(self) -> str | None:
        """落盘（追加式：同 instance 已有文件则续写，不覆盖旧记录）。"""
        if not self._lines:
            return None
        self._root.mkdir(parents=True, exist_ok=True)
        name = self._instance_id or "session"
        path = self._root / f"{name}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            for line in self._lines:
                handle.write(json.dumps(line, ensure_ascii=False, default=_json_default) + "\n")
        self._lines = []
        return str(path)

    def instance_started(self, instance_id: str) -> None:
        self._instance_id = instance_id
        self._append("instance_started", {"instance_id": instance_id, **self._meta})

    def frame_recorded(self, frame: BlockObservationFrame, *, ray: Ray3D | None = None) -> None:
        payload = {
            "frame_id": frame.frame_id,
            "image_path": frame.image_path,
            "captured_at": frame.captured_at,
            "capture_pose": frame.capture_pose.to_dict(),
            "center_px": list(frame.center_px),
            "corners_px": [list(corner) for corner in frame.corners_px],
            "detection_quality": frame.detection_quality,
            "angle_deg": frame.angle_deg,
        }
        if ray is not None:
            payload["ray_origin_mm"] = [float(v) for v in ray.origin_mm]
            payload["ray_direction"] = [float(v) for v in ray.direction]
        self._append("frame_recorded", payload)

    def triangulated(self, result: TriangulationResult, *, reprojection_px: float, track_spread_mm: float) -> None:
        self._append(
            "triangulated",
            {
                "point_mm": [float(v) for v in result.point_mm],
                "residual_mm": [float(v) for v in result.residual_mm],
                "condition_number": result.condition_number,
                "lateral_baseline_mm": result.lateral_baseline_mm,
                "parallax_deg": result.parallax_deg,
                "reprojection_rms_px": reprojection_px,
                "track_spread_mm": track_spread_mm,
            },
        )

    def failure(self, reason: HeightFailureReason, *, detail: str = "", station: str = "") -> None:
        self._append("failure", {"reason": reason.value, "detail": detail, "station": station})

    def reset(self, reason: ResetReason, *, station: str = "") -> None:
        self._append("window_reset", {"reason": reason.value, "station": station})

    def discarded(self, frame_id: str, *, detail: str) -> None:
        self._append("frame_discarded", {"frame_id": frame_id, "detail": detail})

    def concluded(self, measurement: BlockMeasurement, *, duration_s: float) -> None:
        self._append(
            "concluded",
            {
                "status": measurement.quality.status,
                "instance_id": measurement.instance_id,
                "top_contact_z_m": measurement.top_contact_z_m,
                "height_m": measurement.height_m,
                "bound_frame_id": measurement.bound_frame_id,
                "failure_count": measurement.quality.failure_count,
                "duration_s": duration_s,
            },
        )

    def pending_ids(self) -> tuple[str, ...]:
        """已产生但尚未 flush 的证据行 id（finalize 时进入 BlockMeasurement.evidence_ids）。"""
        return tuple(line["id"] for line in self._lines)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_default(value):
    if isinstance(value, (np.floating, np.integer)):
        return float(value)
    raise TypeError(f"不可序列化的证据字段: {type(value)}")


class MultiViewHeightMeasurement:
    """逐实例双目/多目高度测量服务（issue #1332，服务对象范式、依赖构造注入）。

    依赖形态（全部注入，测试替身只伪造 I/O 边界）：
    - ``robot``：``await get_pose() -> RobotPose``（运动后实测法兰位姿）；
    - ``vision``：``await capture_block_frame(...) -> BlockFrameDetections``（像素候选，
      不做单目 Z 解算）、``effective_model()``、``table_plane_touch_z()``；
    - ``motion``：``station_pose(waypoint) -> RobotPose | None``（观察位位姿查询，
      选基线最大站用）、``await goto_station(waypoint)``、
      ``await move_centered(pose, area=...)``（归中微移）。

    质量闸阈值全部是构造参数（现场相机与机器人重复性实测后可调，不沿用
    旧单目估高历史数字）；``max_failures`` 默认 3（issue #1332 失败计数补充：
    单物块会话内累计，成功帧不清零，无隐藏超时兜底）。
    """

    def __init__(
        self,
        *,
        robot,
        vision,
        log: Callable[[str, str], None] | None = None,
        evidence_root: str | Path = "data/evidence/multiview",
        max_failures: int = 3,
        settle_delay_s: float = 0.3,
        min_parallax_deg: float = 1.0,
        min_lateral_baseline_mm: float = 40.0,
        max_reprojection_px: float = 3.0,
        max_ray_residual_mm: float = 5.0,
        static_xy_threshold_m: float = 0.015,
        static_angle_threshold_deg: float = 10.0,
        association_radius_px: float = 60.0,
    ):
        self._robot = robot
        self._vision = vision
        self._log_cb = log
        self._evidence_root = Path(evidence_root)
        self._max_failures = int(max_failures)
        self._settle_delay_s = float(settle_delay_s)
        self._min_parallax_deg = float(min_parallax_deg)
        self._min_lateral_baseline_mm = float(min_lateral_baseline_mm)
        self._max_reprojection_px = float(max_reprojection_px)
        self._max_ray_residual_mm = float(max_ray_residual_mm)
        self._static_xy_threshold_m = float(static_xy_threshold_m)
        self._static_angle_threshold_deg = float(static_angle_threshold_deg)
        self._association_radius_px = float(association_radius_px)

    # ─── 主入口 ───

    async def measure_instance(
        self,
        *,
        instance: MeasurableInstance,
        waypoint: str,
        stations: Sequence[str],
        motion,
        exclude_near: Sequence[tuple[float, float]] = (),
    ) -> BlockMeasurement:
        """按候选观察位完成默认双目/条件多目，返回逐实例测量和证据。

        ``instance`` 是测量请求唯一身份与初始提示（agent 观察域发布的 canonical
        实例；instance_id/color/size_mm/center_xy_m 均来自该值对象）。waypoint 是
        主观察位；stations 是完整候选序列（含主位），切换按有效横向基线最大化
        进行；exclude_near 与既有消歧管线同语义（建图先验/已放置排除集由调用方
        显式传入，视觉不持有任务状态）。

        静止检查不通过、身份不确定或物块被移动时立即返回 ``status=inconsistent``
        的结构化结果（本模块不重置窗口换身份继续），由调用方触发观察链重观测、
        生成移动事件并重新取得实例；失败次数达上限返回 ``status=unresolved``。
        """
        model = self._vision.effective_model()
        if model is None:
            raise MultiViewMeasurementError("多目高度测量需要已发布的全局相机模型")
        color_zh = to_zh(instance.color)
        color_en = to_en(instance.color)
        station_sequence = [waypoint] + [name for name in stations if name != waypoint]
        tried: list[str] = []
        window = _MultiviewWindow(instance_id=instance.instance_id)
        evidence = _EvidenceSession(self._evidence_root, color=color_zh, size_mm=instance.size_mm)
        evidence.instance_started(instance.instance_id)
        started = datetime.now(timezone.utc)

        while True:
            if window.failure_count >= self._max_failures:
                return self._finalize(color_zh, instance.size_mm, window, evidence, started, status="unresolved")
            station = self._choose_next_station(window.frames, station_sequence, tried, model, motion)
            if station is None:
                # 一轮候选位耗尽仍未过质量闸（方案 §5.2）：质量类异常此时统一
                # 累计一次，随后重走候选序列（未达失败上限）；即时异常类
                # （漏检/身份/静止/采集层）在发生现场已逐次计数
                if window.gate_reason is not None:
                    self._register_failure(
                        window, evidence, window.gate_reason, detail="候选观察位序列一轮耗尽仍未过质量闸"
                    )
                    window.gate_reason = None
                tried.clear()
                continue
            tried.append(station)

            # ── 粗拍：建立或延续轨迹（漏检/身份不确定在此处理）──
            frame = await self._capture_frame(
                station,
                color_en=color_en,
                color_zh=color_zh,
                size_mm=instance.size_mm,
                window=window,
                motion=motion,
                model=model,
                evidence=evidence,
                instance=instance,
                exclude_near=exclude_near,
            )
            if frame is None:
                if window.inconsistent_reason is not None:
                    # 连续性无法证明（漏检/身份不确定）：返回结构化 inconsistent，
                    # 由调用方触发 #1331 重观测，不换身份继续
                    return self._finalize(color_zh, instance.size_mm, window, evidence, started, status="inconsistent")
                continue  # 失败处理与计数已在 _capture_frame 内完成

            if not window.frames:
                # ── 首帧：完整光心归中（决议 14：入口即从粗拍执行完整光心归中）──
                evidence.frame_recorded(frame, ray=self._ray_for(model, frame))
                window.frames.append(frame)
                fine = await self._centered_reobservation(
                    frame,
                    color_en=color_en,
                    color_zh=color_zh,
                    size_mm=instance.size_mm,
                    motion=motion,
                    model=model,
                    window=window,
                    evidence=evidence,
                )
                if fine is None:
                    if window.inconsistent_reason is not None:
                        return self._finalize(
                            color_zh, instance.size_mm, window, evidence, started, status="inconsistent"
                        )
                    continue  # 精拍失败已处理（含窗口作废），从粗拍重新开始
                evidence.frame_recorded(fine, ray=self._ray_for(model, fine))
                window.frames.append(fine)
                # 粗拍 + 归中精拍即默认双目，直接落入质量评估
            else:
                # ── 关联 + 静止检查（窗口已有轨迹）──
                if not self._matches_requested_instance(
                    instance, window.frames[-1], frame, window.track_point_mm, model
                ):
                    self._register_failure(window, evidence, HeightFailureReason.IDENTITY_UNCERTAIN, station=station)
                    return self._finalize(color_zh, instance.size_mm, window, evidence, started, status="inconsistent")
                static = self._static_check(window, frame, model)
                if not static.passed:
                    self._register_failure(
                        window,
                        evidence,
                        HeightFailureReason.STATIC_CHECK_FAILED,
                        detail=static.reason,
                        station=station,
                    )
                    return self._finalize(color_zh, instance.size_mm, window, evidence, started, status="inconsistent")
                evidence.frame_recorded(frame, ray=self._ray_for(model, frame))
                window.frames.append(frame)

            # ── 联合三角化 + 质量闸 ──
            quality_gate = self._evaluate_window(window, model, evidence)
            if quality_gate is not None:
                return self._finalize(
                    color_zh, instance.size_mm, window, evidence, started, status="valid", quality=quality_gate
                )

    # ─── 单一职责方法（方案 §4.2 签名） ───

    async def _capture_frame(
        self,
        station: str,
        *,
        color_en: str,
        color_zh: str,
        size_mm: float,
        window: _MultiviewWindow,
        motion,
        model: GlobalCameraModel,
        evidence: _EvidenceSession,
        instance: MeasurableInstance,
        exclude_near: Sequence[tuple[float, float]],
    ) -> BlockObservationFrame | None:
        """移动到观察位 → 稳定等待 → 实测位姿 → 拍照 → 像素候选 → 选定/关联。

        返回 None 表示本帧无有效观测（漏检/身份不确定），失败计数与不一致
        标记已处理；相机采集层异常原样上抛由调用方按「保留轨迹」处理。
        """
        await motion.goto_station(station)
        if self._settle_delay_s > 0:
            await asyncio.sleep(self._settle_delay_s)
        capture_pose = await self._robot.get_pose()
        try:
            batch: BlockFrameDetections = await self._vision.capture_block_frame(
                color_en, capture_pose, waypoint=station
            )
        except (OSError, RuntimeError) as exc:
            # 明确归因相机采集层：物块未被证明移动，保留已有轨迹（决议 14 例外）
            self._register_failure(
                window, evidence, HeightFailureReason.CAPTURE_FAILED, detail=str(exc), station=station
            )
            return None
        if not batch.detections:
            if window.frames:
                # 窗口有轨迹时漏检：无法证明物块未被移动 → 调用方重观测
                self._register_failure(window, evidence, HeightFailureReason.MISS, station=station)
                self._mark_inconsistent(window, evidence, ResetReason.MISS_WITH_TRACK, station=station)
            else:
                self._register_failure(window, evidence, HeightFailureReason.MISS, station=station)
            return None

        candidates = list(batch.detections)
        if not window.frames:
            selected = self._select_first_candidate(candidates, model, capture_pose, instance.center_xy_m, exclude_near)
        else:
            selected = self._select_associated_candidate(candidates, model, capture_pose, window)
        if selected is None:
            self._register_failure(window, evidence, HeightFailureReason.IDENTITY_UNCERTAIN, station=station)
            if window.frames:
                # 窗口有轨迹时关联失败：无法确认仍是请求实例 → 调用方重观测
                self._mark_inconsistent(window, evidence, ResetReason.IDENTITY_UNCERTAIN, station=station)
            return None
        return self._build_frame(batch, selected, color_zh, size_mm, model, waypoint=station)

    def _select_first_candidate(
        self,
        candidates: list[ColorCandidate],
        model: GlobalCameraModel,
        capture_pose: RobotPose,
        center_xy_m: tuple[float, float] | None,
        exclude_near: Sequence[tuple[float, float]],
    ) -> ColorCandidate | None:
        """首帧候选选择：世界系排除集过滤 + 唯一性/请求实例位置最近（与既有消歧同语义）。

        center_xy_m 来自请求实例（测量身份的位置提示；None = 无先验）。
        """
        available = [det for det in candidates if not self._near_any(det, model, capture_pose, exclude_near)]
        if not available or (len(available) > 1 and center_xy_m is None):
            return None
        if len(available) == 1:
            return available[0]
        return min(
            available,
            key=lambda det: _xy_distance(
                self._world_xy_mm(det.center_px, model, capture_pose, model.anchor_touch_z), center_xy_m
            ),
        )

    def _select_associated_candidate(
        self,
        candidates: list[ColorCandidate],
        model: GlobalCameraModel,
        capture_pose: RobotPose,
        window: _MultiviewWindow,
    ) -> ColorCandidate | None:
        """后续帧候选选择：轨迹重投影邻域内唯一最近者（多候选不唯一 = None）。

        无三维轨迹（首帧后的归中精拍）时用首帧世界 XY 在参考锚平面上构造
        参考点重投影（归中微移厘米级，锚平面近似的邻域解释半径足够）。
        """
        if window.track_point_mm is not None:
            reference_point = window.track_point_mm
        else:
            first_xy = self._frame_world_xy_mm(model, window.frames[0])
            reference_point = np.array([first_xy[0], first_xy[1], model.anchor_touch_z * 1000.0])
        predicted = model.reproject_contact_point(capture_pose, reference_point)
        within = [det for det in candidates if _pixel_distance(det.center_px, predicted) <= self._association_radius_px]
        if len(within) != 1:
            return None
        return within[0]

    def _matches_requested_instance(
        self,
        instance: MeasurableInstance,
        reference: BlockObservationFrame,
        candidate: BlockObservationFrame,
        track_point_mm: np.ndarray | None,
        model: GlobalCameraModel | None = None,
    ) -> bool:
        """验证窗口内各帧是否仍与请求实例一致（颜色/规格/位置，按现有判据）。

        颜色/规格一致性由同色查询与请求构造保证（帧 color/size_mm 均派生自请求
        instance），此处复核候选不张冠李戴；位置一致性由像素邻域关联
        （``_select_associated_candidate``）与静止检查（``_static_check``）保证。
        本方法只验证、不命名实体：不一致即由调用方触发重观测（#1360）。
        """
        if to_en(candidate.color) != instance.color or candidate.size_mm != instance.size_mm:
            return False
        return bool(reference.corners_px and candidate.corners_px)

    def _static_check(
        self, window: _MultiviewWindow, frame: BlockObservationFrame, model: GlobalCameraModel
    ) -> StaticCheckResult:
        """静止检查：新帧以当前轨迹接触高度解算 XY，与轨迹 XY 比对；方向按 90° 规范角比对。"""
        track = window.track_point_mm
        if track is None:
            return StaticCheckResult(passed=True, xy_deviation_mm=0.0, angle_deviation_deg=None)
        plane_z = float(track[2]) / 1000.0
        frame_xy = self._world_xy_mm(frame.center_px, model, frame.capture_pose, plane_z)
        xy_deviation = _xy_distance(frame_xy, (float(track[0]), float(track[1])))
        angle_deviation: float | None = None
        if frame.angle_deg is not None:
            reference_angle = next(
                (other.angle_deg for other in reversed(window.frames) if other.angle_deg is not None), None
            )
            if reference_angle is not None:
                angle_deviation = abs(wrap90(frame.angle_deg - reference_angle))
        if xy_deviation > self._static_xy_threshold_m * 1000.0:
            return StaticCheckResult(
                passed=False,
                xy_deviation_mm=xy_deviation,
                angle_deviation_deg=angle_deviation,
                reason=f"XY 偏差 {xy_deviation:.1f}mm 超静止阈值 {self._static_xy_threshold_m * 1000:.1f}mm",
            )
        if angle_deviation is not None and angle_deviation > self._static_angle_threshold_deg:
            return StaticCheckResult(
                passed=False,
                xy_deviation_mm=xy_deviation,
                angle_deviation_deg=angle_deviation,
                reason=f"非等价方向变化 {angle_deviation:.1f}° 超阈值 {self._static_angle_threshold_deg:.1f}°",
            )
        return StaticCheckResult(passed=True, xy_deviation_mm=xy_deviation, angle_deviation_deg=angle_deviation)

    def _choose_next_station(
        self,
        frames: Sequence[BlockObservationFrame],
        candidates: Sequence[str],
        tried: Sequence[str],
        model: GlobalCameraModel,
        motion,
    ) -> str | None:
        """选择下一个候选观察位：与最近有效帧光心的有效横向基线最大化。"""
        remaining = [name for name in candidates if name not in tried]
        if not remaining:
            return None
        if not frames:
            return remaining[0]
        last_center = _camera_center_mm(model, frames[-1].capture_pose)
        last_ray = self._ray_for(model, frames[-1])

        def lateral_distance(name: str) -> float:
            pose = motion.station_pose(name)
            if pose is None:
                return -1.0
            delta = _camera_center_mm(model, pose) - last_center
            return float(np.linalg.norm(delta - np.dot(delta, last_ray.direction) * last_ray.direction))

        best = max(remaining, key=lateral_distance)
        return best if lateral_distance(best) >= 0 else remaining[0]

    def _register_failure(
        self,
        window: _MultiviewWindow,
        evidence: _EvidenceSession,
        reason: HeightFailureReason,
        *,
        detail: str = "",
        station: str = "",
    ) -> bool:
        """计一次异常（成功帧不清零）；返回是否已达失败次数上限。"""
        window.failure_count += 1
        evidence.failure(reason, detail=detail, station=station)
        self._log(
            "multiview_failure", f"物块测量异常 {window.failure_count}/{self._max_failures}: {reason.value} {detail}"
        )
        return window.failure_count >= self._max_failures

    def _mark_inconsistent(
        self, window: _MultiviewWindow, evidence: _EvidenceSession, reason: ResetReason, *, station: str = ""
    ) -> None:
        """窗口连续性无法证明（漏检/身份不确定/移动）：整组作废并标记返回，不换身份继续。

        ``inconsistent_reason`` 由主循环读取并返回结构化 ``status=inconsistent``
        的结果；实例身份仍是请求的 canonical instance，本模块不生成也不更换。
        """
        window.inconsistent_reason = reason
        evidence.reset(reason, station=station)

    def _evaluate_window(
        self, window: _MultiviewWindow, model: GlobalCameraModel, evidence: _EvidenceSession
    ) -> HeightQuality | None:
        """联合三角化 + 质量闸：全绿返回 HeightQuality(valid)，否则计失败返回 None。

        异常帧按重投影残差剔除后重算（剔除的是新帧时保留其余窗口）；基线/
        视差不足不重置窗口（物块未动，有效帧保留，换位继续）。
        """
        if len(window.frames) < 2:
            return None
        try:
            result = triangulate_rays([self._ray_for(model, frame) for frame in window.frames])
        except TriangulationError as exc:
            # 质量类异常：待序列耗尽统一计数（§5.2），证据仍留痕
            window.gate_reason = HeightFailureReason.QUALITY_BELOW_GATE
            evidence.failure(HeightFailureReason.QUALITY_BELOW_GATE, detail=str(exc))
            return None
        reprojection = self._reprojection_rms_px(model, window.frames, result.point_mm)
        track_spread = self._track_spread_mm(model, window.frames, result.point_mm)
        evidence.triangulated(result, reprojection_px=reprojection, track_spread_mm=track_spread)

        if result.lateral_baseline_mm < self._min_lateral_baseline_mm or result.parallax_deg < self._min_parallax_deg:
            # 基线不足（决议 15：换观察位继续，物块未动不重置实例）。近共线帧对
            # 不构成有效约束——留在联合解里会把检测亚像素差沿弱约束方向放大成
            # 厘米级 Z 偏差（e2e 实测：光轴双目 + 远站三帧联合解偏 24mm），窗口
            # 收缩到最新一帧；track 不更新（Z 不可观，病态三维点会污染关联与
            # 静止检查）。不即时计失败——方案 §5.2：质量类异常（基线/三角化
            # 不达标）在候选位序列一轮耗尽时统一累计一次，换站继续是正常路径
            window.gate_reason = HeightFailureReason.BASELINE_INSUFFICIENT
            if len(window.frames) > 1:
                keep = window.frames[-1]
                for dropped in window.frames[:-1]:
                    evidence.discarded(dropped.frame_id, detail="近共线帧（基线不足，收缩窗口重建双目）")
                window.frames = [keep]
            return None
        if result.max_residual_mm > self._max_ray_residual_mm or reprojection > self._max_reprojection_px:
            # 残差最大帧视为异常观测剔除（决议 11），重算窗口；其余帧保留。
            # track 同样不更新（含异常帧的解不可信），下一轮重算后再提交
            # 同基线不足：质量类异常待候选序列耗尽统一计数（§5.2）
            window.gate_reason = HeightFailureReason.QUALITY_BELOW_GATE
            worst = int(np.argmax(result.residual_mm))
            discarded = window.frames.pop(worst)
            evidence.discarded(discarded.frame_id, detail=f"残差 {result.residual_mm[worst]:.2f}mm 超限")
            window.discarded_frame_count += 1
            return None
        window.track_point_mm = result.point_mm
        window.triangulation = result
        return HeightQuality(
            status="valid",
            frame_count=len(window.frames),
            discarded_frame_count=window.discarded_frame_count,
            failure_count=window.failure_count,
            lateral_baseline_mm=result.lateral_baseline_mm,
            parallax_deg=result.parallax_deg,
            reprojection_rms_px=reprojection,
            max_ray_residual_mm=result.max_residual_mm,
            track_spread_mm=track_spread,
            condition_number=result.condition_number,
        )

    def _finalize(
        self,
        color_zh: str,
        size_mm: float,
        window: _MultiviewWindow,
        evidence: _EvidenceSession,
        started: datetime,
        *,
        status: str,
        quality: HeightQuality | None = None,
    ) -> BlockMeasurement:
        """组装逐实例测量结果并落证据（证据只追加不覆盖）。"""
        duration_s = (datetime.now(timezone.utc) - started).total_seconds()
        if status != "valid":
            quality = HeightQuality(
                status=status,
                frame_count=len(window.frames),
                discarded_frame_count=window.discarded_frame_count,
                failure_count=window.failure_count,
            )
            measurement = BlockMeasurement(
                instance_id=window.instance_id or "",
                color=color_zh,
                size_mm=size_mm,
                top_contact_z_m=None,
                top_world_z_m=None,
                height_m=None,
                bound_frame_id=None,
                quality=quality,
            )
            evidence.concluded(measurement, duration_s=duration_s)
            evidence.flush()
            return measurement

        result = window.triangulation
        assert result is not None  # valid 只在三角化后给出
        top_contact_z_m = float(result.point_mm[2]) / 1000.0
        table_touch = self._vision.table_plane_touch_z()
        height_m = None if table_touch is None else top_contact_z_m - table_touch
        bound = self._choose_bound_frame(window.frames, result)
        xy_m = (float(result.point_mm[0]) / 1000.0, float(result.point_mm[1]) / 1000.0)
        measurement = BlockMeasurement(
            instance_id=window.instance_id,
            color=color_zh,
            size_mm=size_mm,
            top_contact_z_m=top_contact_z_m,
            top_world_z_m=None,  # 无独立接触→世界 Z 转换链，不猜世界 Z（方案 §2.1）
            height_m=height_m,
            bound_frame_id=bound.frame_id if bound is not None else None,
            quality=quality if quality is not None else HeightQuality(status="valid"),
            evidence_ids=evidence.pending_ids(),
            xy_m=xy_m,
            angle_deg=bound.angle_deg if bound is not None else None,
            capture_pose=bound.capture_pose if bound is not None else None,
            bound_image_path=bound.image_path if bound is not None else None,
        )
        evidence.concluded(measurement, duration_s=duration_s)
        evidence.flush()
        self._log(
            "multiview_measured",
            f"{color_zh} 块顶接触 {top_contact_z_m * 1000:.1f}mm"
            + (f"，块高 {height_m * 1000:.1f}mm" if height_m is not None else "（台面基准缺失，不派生块高）")
            + f"，{len(window.frames)} 帧基线 {result.lateral_baseline_mm:.0f}mm",
        )
        return measurement

    # ─── 内部几何/工具 ───

    @staticmethod
    def _choose_bound_frame(
        frames: Sequence[BlockObservationFrame], result: TriangulationResult
    ) -> BlockObservationFrame | None:
        """动作绑定帧：重投影残差最小（残差并列时取靠后帧，不机械取最后一帧）。"""
        if not frames:
            return None
        best_index = min(range(len(frames)), key=lambda i: result.residual_mm[i])
        return frames[best_index]

    async def _centered_reobservation(
        self,
        frame: BlockObservationFrame,
        *,
        color_en: str,
        color_zh: str,
        size_mm: float,
        motion,
        model: GlobalCameraModel,
        window: _MultiviewWindow,
        evidence: _EvidenceSession,
    ) -> BlockObservationFrame | None:
        """光心归中精拍：只用参考锚做近似 XY 归中（framing），不输出高度。"""
        centered = centered_capture_pose_from_observation(model, frame.capture_pose, frame.center_px)
        await motion.move_centered(centered, area="source")
        if self._settle_delay_s > 0:
            await asyncio.sleep(self._settle_delay_s)
        capture_pose = await self._robot.get_pose()
        try:
            batch = await self._vision.capture_block_frame(color_en, capture_pose, waypoint=frame.waypoint)
        except (OSError, RuntimeError) as exc:
            self._register_failure(window, evidence, HeightFailureReason.CAPTURE_FAILED, detail=str(exc))
            return None
        if not batch.detections:
            self._register_failure(window, evidence, HeightFailureReason.MISS, detail="归中精拍丢目标")
            self._mark_inconsistent(window, evidence, ResetReason.CENTER_UNRELIABLE)
            return None
        selected = self._select_associated_candidate(list(batch.detections), model, capture_pose, window)
        if selected is None:
            self._register_failure(
                window, evidence, HeightFailureReason.IDENTITY_UNCERTAIN, detail="归中精拍多候选不唯一"
            )
            self._mark_inconsistent(window, evidence, ResetReason.IDENTITY_UNCERTAIN)
            return None
        return self._build_frame(batch, selected, color_zh, size_mm, model, waypoint=frame.waypoint)

    def _build_frame(
        self,
        batch: BlockFrameDetections,
        selected: ColorCandidate,
        color_zh: str,
        size_mm: float,
        model: GlobalCameraModel,
        *,
        waypoint: str = "",
    ) -> BlockObservationFrame:
        corners = tuple((float(px[0]), float(px[1])) for px in selected.corners_px)
        angle = None
        if len(corners) >= 4:
            angle = model.transform_angle(
                [corner for corner in corners], capture_pose=batch.capture_pose, plane_touch_z=model.anchor_touch_z
            )
        return BlockObservationFrame(
            frame_id=f"F-{uuid4().hex[:8]}",
            image_path=batch.image_path,
            captured_at=batch.captured_at,
            capture_pose=batch.capture_pose,
            color=color_zh,
            size_mm=size_mm,
            center_px=tuple(float(v) for v in selected.center_px),
            corners_px=corners,
            detection_quality=selected.quality,
            angle_deg=angle,
            waypoint=waypoint,
        )

    def _ray_for(self, model: GlobalCameraModel, frame: BlockObservationFrame) -> Ray3D:
        return model.pixel_ray_for_contact(frame.capture_pose, frame.center_px)

    def _world_xy_mm(
        self, pixel: tuple[float, float], model: GlobalCameraModel, capture_pose: RobotPose, plane_touch_z: float
    ) -> tuple[float, float]:
        return model.transform(*pixel, capture_pose=capture_pose, plane_touch_z=plane_touch_z)

    def _frame_world_xy_mm(self, model: GlobalCameraModel, frame: BlockObservationFrame) -> tuple[float, float]:
        return self._world_xy_mm(frame.center_px, model, frame.capture_pose, model.anchor_touch_z)

    def _near_any(
        self,
        detection: ColorCandidate,
        model: GlobalCameraModel,
        capture_pose: RobotPose,
        exclude_near: Sequence[tuple[float, float]],
    ) -> bool:
        if not exclude_near:
            return False
        xy = self._world_xy_mm(detection.center_px, model, capture_pose, model.anchor_touch_z)
        return any(_xy_distance(xy, point) < 0.020 * 1000.0 for point in exclude_near)

    def _reprojection_rms_px(
        self, model: GlobalCameraModel, frames: Sequence[BlockObservationFrame], point_mm: np.ndarray
    ) -> float:
        """联合三维点重投影到各帧（去畸变域）与观测中心的像素距离 RMS。"""
        errors = []
        for frame in frames:
            predicted = model.reproject_contact_point(frame.capture_pose, point_mm)
            observed = model.rectify_pixels([frame.center_px])[0]
            errors.append(_pixel_distance(predicted, (float(observed[0]), float(observed[1]))))
        return float(np.sqrt(np.mean(np.square(errors))))

    def _track_spread_mm(
        self, model: GlobalCameraModel, frames: Sequence[BlockObservationFrame], point_mm: np.ndarray
    ) -> float:
        """静止轨迹残差：各帧以联合点接触高度解算的 XY 与联合 XY 的最大距离。"""
        plane_z = float(point_mm[2]) / 1000.0
        spread = 0.0
        for frame in frames:
            frame_xy = self._world_xy_mm(frame.center_px, model, frame.capture_pose, plane_z)
            spread = max(spread, _xy_distance(frame_xy, (float(point_mm[0]), float(point_mm[1]))))
        return spread

    def _log(self, action: str, message: str) -> None:
        if self._log_cb is not None:
            self._log_cb(action, message)


def _pixel_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def _xy_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def wrap90(delta_deg: float) -> float:
    """角度差按正方形 90° 对称折叠（|Δ|∈[0°,45°]；90° 等价旋转不可观测，不作为移动证据）。"""
    wrapped = abs(delta_deg) % 90.0
    return min(wrapped, 90.0 - wrapped)


__all__ = [
    "CalibrationInstance",
    "HeightFailureReason",
    "MainOnlyStationProvider",
    "MultiViewHeightMeasurement",
    "MultiViewMeasurementError",
    "ResetReason",
    "StaticCheckResult",
    "TaskMotionMultiviewAdapter",
    "wrap90",
]
