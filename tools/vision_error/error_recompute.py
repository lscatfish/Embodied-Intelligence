"""视觉误差离线重算（issue #255，issue #257 起落 tools/vision_error/）：算法注入点 + A/B 对比报告。

对存盘会话（samples.json + 每帧原图 + 站位位姿）用注入的解算算法重新
检测/解算，出每算法报告与多算法对比报告。算法改进（如 L1 正方形约束
拟合）用完全相同的输入做 A/B，无需二次现场测量。

解算口径：全局相机模型 transform（按当站位位姿，#590），
与生产 _detect_from_image 的数学完全一致；差异只在像素检出算法本身。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import cv2
from error_analysis import (
    DEFAULT_MIN_SAMPLES,
    DEFAULT_RING_BOUNDS,
    ErrorAnalysisReport,
    ErrorAnalyzer,
    ErrorSample,
    MissingEvent,
)
from error_session import SIX_COLORS

from embodied_agent.calibration.camera_model_store import CAMERA_MODEL_FILE, CameraModelStore, StoredCameraModel
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from robot_protocol.pose import RobotPose


class RecomputeError(RuntimeError):
    """离线重算错误（会话数据缺失等）：CLI 转换为明确错误退出。"""


@runtime_checkable
class SolveAlgorithm(Protocol):
    """解算算法注入点：给定图像与颜色返回像素检出列表（同 ColorDetector.detect 契约）。

    name 用于报告文件命名与对比表标识；默认实现为当前生产算法（minAreaRect）。
    """

    name: str

    def detect(self, image, color: str, waypoint: str) -> list[dict]: ...


class ProductionSolveAlgorithm:
    """当前生产算法：DetectionService PROFILE_THEN_DEFAULT（minAreaRect 中心/角度）。"""

    name = "minarect"

    def __init__(self, detection: DetectionService | None = None):
        self._detection = detection or DetectionService()

    def detect(self, image, color: str, waypoint: str) -> list[dict]:
        detections, _ = self._detection.detect(image, color, waypoint, policy=SearchPolicy.PROFILE_THEN_DEFAULT)
        return detections


# 算法注册表：CLI --algorithm 按名解析；L1 正方形约束拟合落地时在此注册
SOLVE_ALGORITHMS: dict[str, type] = {ProductionSolveAlgorithm.name: ProductionSolveAlgorithm}


def resolve_algorithm(name: str) -> SolveAlgorithm:
    try:
        return SOLVE_ALGORITHMS[name]()
    except KeyError:
        raise RecomputeError(f"未知解算算法: {name}（可选: {', '.join(sorted(SOLVE_ALGORITHMS))}）") from None


@dataclass(frozen=True)
class RecomputeResult:
    """重算结果：存盘样本报告 + 每算法报告 + 对比报告路径。"""

    session_dir: Path
    stored_report: ErrorAnalysisReport
    algorithm_reports: dict[str, ErrorAnalysisReport]
    compare_path: Path


class ErrorRecomputeService:
    """离线重算编排：读存盘会话 → 逐算法重检重算 → 报告落盘。"""

    def __init__(self, *, camera_model_store: CameraModelStore | None = None):
        self._store = camera_model_store or CameraModelStore(CAMERA_MODEL_FILE)

    @staticmethod
    def _pose_from_dict(data: dict) -> RobotPose:
        return RobotPose(**{name: float(data[name]) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")})

    def _load_session(self, session_dir: Path) -> dict:
        path = session_dir / "samples.json"
        if not path.exists():
            raise RecomputeError(f"会话样本文件不存在: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload

    def _resolve_model(self) -> StoredCameraModel:
        stored = self._store.load()
        if stored is None:
            raise RecomputeError("全局相机模型未标定或文件无效，无法离线重算")
        return stored

    async def recompute(
        self,
        session_dir: str | Path,
        algorithms: list[SolveAlgorithm],
        *,
        ring_bounds: tuple[float, float] = DEFAULT_RING_BOUNDS,
        min_samples: int = DEFAULT_MIN_SAMPLES,
    ) -> RecomputeResult:
        """对存盘会话逐算法重新解算并出对比报告。"""
        session_dir = Path(session_dir)
        payload = await asyncio.to_thread(self._load_session, session_dir)
        stored_model = self._resolve_model()
        waypoint = payload["waypoint"]
        width, height = payload["image_width"], payload["image_height"]
        if not width or not height:
            raise RecomputeError(f"会话缺少图像尺寸（无有效站位）: {session_dir}")
        stations = [s for s in payload["stations"] if s["status"] == "captured"]
        colors = list(
            dict.fromkeys([s["color"] for s in payload["samples"]] + [m["color"] for m in payload["missing"]])
        )
        if not colors:
            colors = list(SIX_COLORS)

        # 存盘样本报告（对比基准列）
        analyzer = ErrorAnalyzer(
            image_width=width, image_height=height, ring_bounds=ring_bounds, min_samples=min_samples
        )
        stored_samples = [
            ErrorSample(
                color=s["color"],
                station_index=s["station_index"],
                station_label=s["station_label"],
                pixel_u=s["pixel_u"],
                pixel_v=s["pixel_v"],
                world_x_mm=s["world_x_mm"],
                world_y_mm=s["world_y_mm"],
                world_z_m=float(s.get("world_z_m", 0.0)),
            )
            for s in payload["samples"]
        ]
        stored_missing = [
            MissingEvent(
                color=m["color"],
                station_index=m["station_index"],
                station_label=m["station_label"],
                expected_u=m.get("expected_u"),
                expected_v=m.get("expected_v"),
            )
            for m in payload["missing"]
        ]
        stored_report = analyzer.analyze(stored_samples, stored_missing)

        algorithm_reports: dict[str, ErrorAnalysisReport] = {}
        for algorithm in algorithms:
            samples, missing = await self._resolve_with_algorithm(
                algorithm, stations, colors, waypoint, stored_model, payload, session_dir
            )
            report = analyzer.analyze(samples, missing)
            algorithm_reports[algorithm.name] = report
            text_path = session_dir / f"report_{algorithm.name}.txt"
            await asyncio.to_thread(text_path.write_text, report.render_text(), "utf-8")

        compare_path = session_dir / "report_compare.txt"
        compare_text = self._render_compare(payload, stored_model, stored_report, algorithm_reports)
        await asyncio.to_thread(compare_path.write_text, compare_text, "utf-8")
        return RecomputeResult(
            session_dir=session_dir,
            stored_report=stored_report,
            algorithm_reports=algorithm_reports,
            compare_path=compare_path,
        )

    async def _resolve_with_algorithm(
        self,
        algorithm: SolveAlgorithm,
        stations: list[dict],
        colors: list[str],
        waypoint: str,
        stored_model: StoredCameraModel,
        payload: dict,
        session_dir: Path,
    ) -> tuple[list[ErrorSample], list[MissingEvent]]:
        """逐站位逐色：注入算法重检 → 全局模型按当站位位姿解算（生产口径，#590）。

        平面高度取该色存盘样本的接触高度均值（无样本回落槽底存档）；模型对
        位姿的修正在 transform 内部完成，位移补偿不再单独存在。
        """
        model = stored_model.model
        samples_of = payload["samples"]
        plane_by_color: dict[str, float] = {}
        for color in colors:
            own = [s for s in samples_of if s["color"] == color]
            if own:
                plane_by_color[color] = sum(float(s.get("world_z_m", 0.0)) for s in own) / len(own)
            else:
                plane_by_color[color] = stored_model.plane_archives.slot_floor_touch_z
        samples: list[ErrorSample] = []
        missing: list[MissingEvent] = []
        for station in stations:
            image_path = session_dir / station["image"]
            image = await asyncio.to_thread(cv2.imread, str(image_path))
            if image is None:
                raise RecomputeError(f"无法读取图像: {image_path}")
            pose = self._pose_from_dict(station["pose"])
            for color in colors:
                detections = await asyncio.to_thread(algorithm.detect, image, color, waypoint)
                if not detections:
                    expected = self._expected_pixel(samples, color, model, pose, plane_by_color[color])
                    missing.append(
                        MissingEvent(
                            color=color,
                            station_index=station["index"],
                            station_label=station["label"],
                            expected_u=expected[0] if expected else None,
                            expected_v=expected[1] if expected else None,
                        )
                    )
                    continue
                det = max(detections, key=lambda d: d.get("area", 0.0))  # 取最大面积候选（同生产 detections[0] 语义）
                x_mm, y_mm = model.transform(
                    det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=plane_by_color[color]
                )
                samples.append(
                    ErrorSample(
                        color=color,
                        station_index=station["index"],
                        station_label=station["label"],
                        pixel_u=det["center_u"],
                        pixel_v=det["center_v"],
                        world_x_mm=x_mm,
                        world_y_mm=y_mm,
                        world_z_m=plane_by_color[color],
                    )
                )
        return samples, missing

    @staticmethod
    def _expected_pixel(
        samples: list[ErrorSample], color: str, model, pose: RobotPose, plane_touch_z: float
    ) -> tuple[float, float] | None:
        """掉色色的预期像素位置：该算法本轮该色世界均值 → 按当站位位姿反投影。"""
        own = [s for s in samples if s.color == color]
        if not own:
            return None
        mean_x = sum(s.world_x_mm for s in own) / len(own)
        mean_y = sum(s.world_y_mm for s in own) / len(own)
        return model.world_to_pixel(mean_x, mean_y, capture_pose=pose, plane_touch_z=plane_touch_z)

    @staticmethod
    def _render_compare(
        payload: dict,
        stored_model: StoredCameraModel,
        stored_report: ErrorAnalysisReport,
        algorithm_reports: dict[str, ErrorAnalysisReport],
    ) -> str:
        """多算法对比表：按颜色列出各算法 n/均值/最大/标准差。"""
        lines = [
            "视觉误差离线重算对比报告",
            "=" * 40,
            f"观察位: {payload['waypoint']} | 模型指纹: {stored_model.fingerprint[:8]}… | "
            f"图像尺寸: {payload['image_width']}x{payload['image_height']}",
            f"算法序列: stored（存盘样本）, {', '.join(algorithm_reports)}",
            "",
        ]
        colors = [c.color for c in stored_report.colors]
        for report in algorithm_reports.values():
            for color in report.colors:
                if color.color not in colors:
                    colors.append(color.color)
        for color in colors:
            lines.append(f"颜色 {color}:")
            lines.append(f"  {'算法':<12}{'n':>4} {'均值mm':>8} {'最大mm':>8} {'标准差mm':>8}")
            reports = [("stored", stored_report), *algorithm_reports.items()]
            for name, report in reports:
                try:
                    stats = report.color(color)
                except KeyError:
                    continue
                lines.append(
                    f"  {name:<12}{stats.sample_count:>4} "
                    f"{ErrorAnalysisReport._fmt(stats.mean_dev_mm):>8} "
                    f"{ErrorAnalysisReport._fmt(stats.max_dev_mm):>8} "
                    f"{ErrorAnalysisReport._fmt(stats.std_dev_mm):>8}"
                )
            lines.append("")
        return "\n".join(lines)


__all__ = [
    "ErrorRecomputeService",
    "ProductionSolveAlgorithm",
    "RecomputeError",
    "RecomputeResult",
    "SOLVE_ALGORITHMS",
    "SolveAlgorithm",
    "resolve_algorithm",
]
