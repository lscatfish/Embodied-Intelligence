"""视觉误差测量会话服务（issue #255，issue #257 起落 tools/vision_error/）：编排层。

走位 → CAPTURE → 六色同帧检测 → 位移补偿解算 → 样本落盘。
混合走位：先按 GridShape 网格自动走位保底覆盖（默认 grid3x3、步长 25mm），
网格完成后由 CLI 进入手调补点循环（用户 jog，回车触发 capture_manual）。

测量口径与生产完全一致：检测走 OpenCVDetectBackend.detect_colors（内部
DetectionService PROFILE_THEN_DEFAULT），解算走全局相机模型（#590）+
现有位移补偿——本服务不另写任何检测/解算逻辑，只编排与记录。

位姿门槛（测量模式，比生产 Z±5mm/旋转±1° 严）：拍照位姿相对标定位
Z 差 >±1mm 或旋转差 >±0.2° → 拒绝该样本（不拍照不记录样本，只记拒绝事件）。

零兜底：点位未示教、标定层缺失、图像读取失败一律显式报错上浮。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
from error_analysis import (
    DEFAULT_MIN_SAMPLES,
    DEFAULT_RING_BOUNDS,
    ErrorAnalyzer,
    ErrorSample,
    MissingEvent,
)

from embodied_agent.calibration.grid_shapes import DEFAULT_SHAPE, resolve_shape
from robot_protocol.pose import RobotPose, quaternion_angle_deg

SIX_COLORS: tuple[str, ...] = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")

# 测量位姿门槛（比生产容差 Z±5mm、旋转±1° 收紧，保证位移补偿纯平移假设成立）
DZ_TOLERANCE_M = 0.001
ROTATION_TOLERANCE_DEG = 0.2

DEFAULT_OUTPUT_ROOT = Path("data/vision_error")


class VisionErrorSessionError(RuntimeError):
    """测量会话错误（点位未示教等）：CLI 转换为明确错误退出。"""


@dataclass(frozen=True)
class StationRecord:
    """一个站位的落盘记录（含被拒绝站位）。"""

    index: int
    label: str
    kind: str  # "grid" | "manual"
    pose: RobotPose
    offset_mm: tuple[float, float] | None  # 网格偏移（手调补点为 None）
    status: str  # "captured" | "rejected"
    image: str | None = None
    reject_reason: str | None = None


@dataclass(frozen=True)
class StationOutcome:
    """capture_station 结果：CLI 据此打印进度/拒绝提示。"""

    status: str  # "captured" | "rejected"
    station_index: int
    label: str
    reject_reason: str | None = None
    detected_colors: tuple[str, ...] = ()
    missing_colors: tuple[str, ...] = ()


def _pose_dict(pose: RobotPose) -> dict[str, float]:
    return {name: float(getattr(pose, name)) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}


class VisionErrorSessionService:
    """测量会话编排：网格走位 + 手调补点 + 样本/缺失/位姿落盘 + 报告生成。"""

    def __init__(
        self,
        *,
        robot,
        backend,
        waypoint: str,
        shape_name: str = DEFAULT_SHAPE,
        step_mm: float = 25.0,
        colors: tuple[str, ...] = SIX_COLORS,
        output_root: str | Path = DEFAULT_OUTPUT_ROOT,
        output_dir: str | Path | None = None,  # 显式输出目录（测试注入）；None 按时间戳创建
        dz_tolerance_m: float = DZ_TOLERANCE_M,
        rotation_tolerance_deg: float = ROTATION_TOLERANCE_DEG,
        ring_bounds: tuple[float, float] = DEFAULT_RING_BOUNDS,
        min_samples: int = DEFAULT_MIN_SAMPLES,
        motion=None,  # HomographyMotion 运动边界对象（走位必须跨运动边界，禁止直连 robot.move_to）
        logger=None,
    ):
        self._robot = robot
        self._backend = backend
        self._motion = motion
        self._waypoint = waypoint
        self._shape = resolve_shape(shape_name)
        self._step_mm = step_mm
        self._colors = colors
        self._output_root = Path(output_root)
        self._output_dir = Path(output_dir) if output_dir is not None else None
        self._dz_tol = dz_tolerance_m
        self._rot_tol = rotation_tolerance_deg
        self._ring_bounds = ring_bounds
        self._min_samples = min_samples
        self._logger = logger

        self._obs_pose: RobotPose | None = None
        self._stored = None  # StoredCameraModel（start 时解析，与检测同一快照）
        self._image_size: tuple[int, int] | None = None  # (width, height)，首个有效站位读取
        self._layer_name: str | None = None
        self._stations: list[StationRecord] = []
        self._samples: list[ErrorSample] = []
        self._missing: list[MissingEvent] = []
        self._sample_poses: list[RobotPose] = []  # 与 _samples 平行（samples.json 逐样本位姿）

    # ─── 状态只读出口（CLI 进度展示 / 测试断言） ───

    @property
    def stations(self) -> list[StationRecord]:
        return list(self._stations)

    @property
    def samples(self) -> list[ErrorSample]:
        return list(self._samples)

    @property
    def missing(self) -> list[MissingEvent]:
        return list(self._missing)

    @property
    def output_dir(self) -> Path:
        if self._output_dir is None:
            raise VisionErrorSessionError("会话未开始（先 await start()）")
        return self._output_dir

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("vision_error", action, message)

    # ─── 会话生命周期 ───

    async def start(self) -> dict:
        """开始会话：校验点位与标定层（零兜底显式报错），创建带时间戳的输出目录。"""
        obs = self._robot.waypoint_pose(self._waypoint)
        if obs is None:
            raise VisionErrorSessionError(f"点位 {self._waypoint} 未示教，请先在点位管理中示教观察位")
        # 模型未标定时 CalibrationNotReadyError 直接上浮（与生产同一解析路径）
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        self._stored = self._backend.stored_model()
        if self._stored is None:
            raise CalibrationNotReadyError("uncalibrated")
        self._obs_pose = obs
        if self._output_dir is None:
            self._output_dir = self._output_root / datetime.now().strftime("%Y%m%d_%H%M%S")
        await asyncio.to_thread(self._output_dir.mkdir, parents=True, exist_ok=True)
        self._log(
            "vision_error_start",
            f"视觉误差测量开始: {self._waypoint}（{self._shape.label}，步长 {self._step_mm:.0f}mm，"
            f"输出 {self._output_dir}）",
        )
        return {
            "waypoint": self._waypoint,
            "shape": self._shape.name,
            "step_mm": self._step_mm,
            "grid_points": self._shape.total_points,
            "output_dir": str(self._output_dir),
        }

    async def run_grid(self) -> list[StationOutcome]:
        """自动网格走位：观察位 + 形状偏移逐点 move_sweep（跨运动边界）→ 拍照采样。"""
        self._require_started()
        if self._motion is None:
            raise VisionErrorSessionError("运动边界对象未注入（motion）")
        outcomes = []
        for index, (dx, dy) in enumerate(self._shape.offsets(self._step_mm / 1000.0)):
            target = RobotPose(
                x=self._obs_pose.x + dx,
                y=self._obs_pose.y + dy,
                z=self._obs_pose.z,
                qw=self._obs_pose.qw,
                qx=self._obs_pose.qx,
                qy=self._obs_pose.qy,
                qz=self._obs_pose.qz,
            )
            await self._motion.move_sweep(target)
            outcomes.append(await self._capture_station("grid", f"grid-{index}", (dx * 1000.0, dy * 1000.0)))
        return outcomes

    async def capture_manual(self) -> StationOutcome:
        """手调补点：用户 jog 到目标位置后在当前位姿拍照采样。"""
        self._require_started()
        manual_count = sum(1 for s in self._stations if s.kind == "manual")
        return await self._capture_station("manual", f"manual-{manual_count}", None)

    def _require_started(self) -> None:
        if self._obs_pose is None or self._stored is None:
            raise VisionErrorSessionError("会话未开始（先 await start()）")

    # ─── 单站位采样 ───

    def _check_pose_gate(self, pose: RobotPose) -> str | None:
        """测量位姿门槛：超过返回拒绝原因文案，未超过返回 None。

        Z 门槛对观察位示教高度（测量站位纪律：同高度 XY 采样才可比）；
        旋转门槛对标定基准朝向（模型唯一硬前提，#590）。
        """
        delta_z_m = pose.z - self._obs_pose.z
        rotation_deg = quaternion_angle_deg(pose.quaternion, self._stored.model.reference_pose.quaternion)
        if abs(delta_z_m) > self._dz_tol:
            return f"拍照位姿 Z 差 {delta_z_m * 1000:+.2f}mm 超过 ±{self._dz_tol * 1000:.0f}mm，请调整臂高后重试该站位"
        if rotation_deg > self._rot_tol:
            return f"拍照位姿旋转差 {rotation_deg:.2f}° 超过 ±{self._rot_tol}°，请调整姿态后重试该站位"
        return None

    def _expected_pixel(self, color: str, pose: RobotPose) -> tuple[float, float] | None:
        """掉色色的预期像素位置：该色样本世界均值 → 按当站位位姿反投影回像素（#590）。

        该色此前无任何样本时不可得（无均值可算），返回 None。
        """
        own = [s for s in self._samples if s.color == color]
        if not own:
            return None
        mean_x = sum(s.world_x_mm for s in own) / len(own)
        mean_y = sum(s.world_y_mm for s in own) / len(own)
        mean_z = sum(s.world_z_m for s in own) / len(own)
        return self._stored.model.world_to_pixel(mean_x, mean_y, capture_pose=pose, plane_touch_z=mean_z)

    async def _capture_station(self, kind: str, label: str, offset_mm: tuple[float, float] | None) -> StationOutcome:
        """单站位：位姿门槛 → 六色同帧检测 → 样本/缺失记录 → 原图与位姿落盘。"""
        index = len(self._stations)
        pose = await self._robot.get_pose()

        reject_reason = self._check_pose_gate(pose)
        if reject_reason is not None:
            self._stations.append(
                StationRecord(
                    index=index,
                    label=label,
                    kind=kind,
                    pose=pose,
                    offset_mm=offset_mm,
                    status="rejected",
                    reject_reason=reject_reason,
                )
            )
            await self._persist_samples()
            self._log("vision_error_rejected", f"站位 {label} 被拒绝: {reject_reason}")
            return StationOutcome(status="rejected", station_index=index, label=label, reject_reason=reject_reason)

        # 六色同帧检测（生产口径：一次 CAPTURE，逐色检测共用同一张图）
        batches = await self._backend.detect_colors(list(self._colors), self._waypoint, pose)
        image_path = batches[self._colors[0]].image_path

        image_filename = f"station_{index:03d}{Path(image_path).suffix}"
        await asyncio.to_thread(shutil.copyfile, image_path, self.output_dir / image_filename)
        if self._image_size is None:
            image = await asyncio.to_thread(cv2.imread, image_path)
            if image is None:
                raise VisionErrorSessionError(f"无法读取图像: {image_path}")
            self._image_size = (int(image.shape[1]), int(image.shape[0]))

        detected: list[str] = []
        missed: list[str] = []
        for color in self._colors:
            batch = batches[color]
            if not batch.objects:
                expected = self._expected_pixel(color, pose)
                self._missing.append(
                    MissingEvent(
                        color=color,
                        station_index=index,
                        station_label=label,
                        expected_u=expected[0] if expected else None,
                        expected_v=expected[1] if expected else None,
                    )
                )
                missed.append(color)
                continue
            det = batch.detections[0]  # 与 objects[0] 平行（同一次检测循环产出）
            obj = batch.objects[0]
            self._samples.append(
                ErrorSample(
                    color=color,
                    station_index=index,
                    station_label=label,
                    pixel_u=det["center_u"],
                    pixel_v=det["center_v"],
                    world_x_mm=obj.x * 1000.0,
                    world_y_mm=obj.y * 1000.0,
                    world_z_m=obj.z,
                )
            )
            self._sample_poses.append(pose)
            detected.append(color)

        self._stations.append(
            StationRecord(
                index=index,
                label=label,
                kind=kind,
                pose=pose,
                offset_mm=offset_mm,
                status="captured",
                image=image_filename,
            )
        )
        await self._persist_samples()
        self._log(
            "vision_error_capture",
            f"站位 {label}: 检出 {len(detected)} 色" + (f"，缺失 {','.join(missed)}" if missed else ""),
        )
        return StationOutcome(
            status="captured",
            station_index=index,
            label=label,
            detected_colors=tuple(detected),
            missing_colors=tuple(missed),
        )

    # ─── 落盘 ───

    def _samples_payload(self) -> dict:
        return {
            "version": 2,
            "waypoint": self._waypoint,
            "shape": self._shape.name,
            "step_mm": self._step_mm,
            "started_at": datetime.now().isoformat(),
            "image_width": self._image_size[0] if self._image_size else None,
            "image_height": self._image_size[1] if self._image_size else None,
            "dz_tolerance_mm": self._dz_tol * 1000.0,
            "rotation_tolerance_deg": self._rot_tol,
            "model_reference_pose": _pose_dict(self._stored.model.reference_pose),
            "plane_archives": self._stored.plane_archives.to_dict(),
            "stations": [
                {
                    "index": s.index,
                    "label": s.label,
                    "kind": s.kind,
                    "offset_mm": list(s.offset_mm) if s.offset_mm else None,
                    "pose": _pose_dict(s.pose),
                    "image": s.image,
                    "status": s.status,
                    "reject_reason": s.reject_reason,
                }
                for s in self._stations
            ],
            "samples": [
                {
                    "color": s.color,
                    "station_index": s.station_index,
                    "station_label": s.station_label,
                    "pixel_u": s.pixel_u,
                    "pixel_v": s.pixel_v,
                    "world_x_mm": s.world_x_mm,
                    "world_y_mm": s.world_y_mm,
                    "world_z_m": s.world_z_m,
                    "image": self._stations[s.station_index].image,
                    "pose": _pose_dict(self._sample_poses[i]),
                }
                for i, s in enumerate(self._samples)
            ],
            "missing": [
                {
                    "color": m.color,
                    "station_index": m.station_index,
                    "station_label": m.station_label,
                    "expected_u": m.expected_u,
                    "expected_v": m.expected_v,
                    "image": self._stations[m.station_index].image,
                }
                for m in self._missing
            ],
        }

    async def _persist_samples(self) -> None:
        payload = self._samples_payload()
        await asyncio.to_thread(
            (self.output_dir / "samples.json").write_text,
            json.dumps(payload, ensure_ascii=False, indent=2),
            "utf-8",
        )

    async def finalize(self) -> Path:
        """生成统计报告（report.txt）：按色/按环带散差 + 警示 + 可检出边界。"""
        self._require_started()
        width, height = self._image_size or (0, 0)
        analyzer = ErrorAnalyzer(
            image_width=width,
            image_height=height,
            ring_bounds=self._ring_bounds,
            min_samples=self._min_samples,
        )
        report = analyzer.analyze(self._samples, self._missing)
        text = report.render_text()
        path = self.output_dir / "report.txt"
        await asyncio.to_thread(path.write_text, text, "utf-8")
        self._log("vision_error_finalize", f"报告已生成: {path}")
        return path


__all__ = [
    "DEFAULT_OUTPUT_ROOT",
    "DZ_TOLERANCE_M",
    "ROTATION_TOLERANCE_DEG",
    "SIX_COLORS",
    "StationOutcome",
    "StationRecord",
    "VisionErrorSessionError",
    "VisionErrorSessionService",
]
