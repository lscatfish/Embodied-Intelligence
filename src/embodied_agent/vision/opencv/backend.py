"""OpenCVDetectBackend：组合 detector + homography + 图像读取。"""

from __future__ import annotations

import asyncio

import cv2

from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.detector import ColorDetector
from embodied_agent.vision.opencv.homography import HomographyModel


class OpenCVDetectBackend:
    """OpenCV 检测后端。持有 VmClient 用于 CAPTURE 拍照，本地做检测 + 坐标解算。"""

    def __init__(
        self,
        models: dict[str, HomographyModel],
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        vm_client=None,
    ):
        self._models = models
        self._image_dir = image_dir
        self._detector = detector or ColorDetector()
        self._vm_client = vm_client  # VmClient | None（用于 CAPTURE 拍照）

    async def detect(
        self,
        color: str,
        waypoint: str,
        *,
        image_path: str | None = None,
        current_pose_xy: tuple[float, float] | None = None,
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回世界坐标系下的 VisionObject 列表。

        image_path: 图像路径。为 None 时通过 VmClient CAPTURE 拍照后取最新图。
        current_pose_xy: 当前机器人 XY (m)。提供时做位移补偿（多点采样）。
        """
        model = self._models.get(waypoint)
        if model is None or not model.is_calibrated:
            raise RuntimeError(f"观察位 {waypoint} 未标定，无法执行 OpenCV 检测")

        if image_path is None and self._vm_client is not None:
            await self._vm_client.capture_task_card()
        path = image_path or self._latest_image()
        detections = await asyncio.to_thread(self._detect_sync, path, color)

        results = []
        for det in detections:
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"])
            if current_pose_xy is not None:
                x_mm, y_mm = self._compensate_displacement(x_mm, y_mm, current_pose_xy=current_pose_xy, model=model)
            angle_deg = model.transform_angle(det["corners_px"])
            results.append(VisionObject(x=x_mm, y=y_mm, angle=angle_deg))
        return results

    def _detect_sync(self, path: str, color: str) -> list[dict]:
        """同步检测（在 to_thread 中执行，不阻塞事件循环）。"""
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        return self._detector.detect(image, color)

    def _latest_image(self) -> str:
        from pathlib import Path

        img_dir = Path(self._image_dir)
        files = sorted(img_dir.glob("*.jpeg"), key=lambda f: f.stat().st_mtime, reverse=True)
        if not files:
            raise FileNotFoundError(f"图像目录为空: {self._image_dir}")
        return str(files[0])

    def _compensate_displacement(
        self, x_mm: float, y_mm: float, *, current_pose_xy: tuple[float, float], model: HomographyModel
    ) -> tuple[float, float]:
        """位移补偿：相机从标定位平移到当前位时，修正世界坐标。

        current_pose_xy: 当前机器人 XY (m)
        model.calibration_pose: 标定时机器人 XY (m)
        """
        if model.calibration_pose is None:
            return (x_mm, y_mm)
        dx_mm = (current_pose_xy[0] - model.calibration_pose[0]) * 1000.0
        dy_mm = (current_pose_xy[1] - model.calibration_pose[1]) * 1000.0
        return (x_mm + dx_mm, y_mm + dy_mm)

    @staticmethod
    def average_detections(detections: list[tuple[float, float]]) -> tuple[float, float]:
        """K 点采样取平均。detections: [(x_mm, y_mm), ...]"""
        if not detections:
            return (0.0, 0.0)
        n = len(detections)
        avg_x = sum(d[0] for d in detections) / n
        avg_y = sum(d[1] for d in detections) / n
        return (avg_x, avg_y)
