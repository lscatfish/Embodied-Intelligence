"""OpenCVDetectBackend：组合 detector + homography + 图像读取。"""

from __future__ import annotations

import cv2
import numpy as np

from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.detector import ColorDetector
from embodied_agent.vision.opencv.homography import HomographyModel


class OpenCVDetectBackend:
    """OpenCV 检测后端。CAPTURE 拍照由外部完成，本类负责读图 → 检测 → 世界坐标。"""

    def __init__(
        self,
        models: dict[str, HomographyModel],
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
    ):
        self._models = models
        self._image_dir = image_dir
        self._detector = detector or ColorDetector()

    async def detect(self, color: str, waypoint: str, *, image_path: str | None = None) -> list[VisionObject]:
        """检测指定颜色目标，返回世界坐标系下的 VisionObject 列表。

        image_path: 图像路径（由 CAPTURE 流程提供）。为 None 时从 image_dir 取最新文件。
        """
        model = self._models.get(waypoint)
        if model is None or not model.is_calibrated:
            raise RuntimeError(f"观察位 {waypoint} 未标定，无法执行 OpenCV 检测")

        path = image_path or self._latest_image()
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")

        detections = self._detector.detect(image, color)
        results = []
        for det in detections:
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"])
            angle_deg = model.transform_angle(det["corners_px"])
            results.append(VisionObject(x=x_mm, y=y_mm, angle=angle_deg))
        return results

    def _latest_image(self) -> str:
        from pathlib import Path

        img_dir = Path(self._image_dir)
        files = sorted(img_dir.glob("*.jpeg"), key=lambda f: f.stat().st_mtime, reverse=True)
        if not files:
            raise FileNotFoundError(f"图像目录为空: {self._image_dir}")
        return str(files[0])
