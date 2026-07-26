"""HomographyModel：一个观察位 × 一个高度 = 一个实例。像素 → 世界坐标映射。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

_CALIB_DIR = Path("data/calibration/homography")
_REPROJ_GOOD_PX = 2.0
_REPROJ_MAX_PX = 3.0


class HomographyModel:
    """单应性矩阵模型。标定时从点对计算，运行时做像素→世界坐标映射。"""

    def __init__(self, waypoint: str, height: float = 0.0):
        self.waypoint = waypoint
        self.height = height
        self._matrix: np.ndarray | None = None
        self._reproj_error: float = 0.0
        self._point_count: int = 0
        self._calibrated_at: str = ""
        self.calibration_pose: tuple[float, float] | None = None  # 标定时机器人 XY (m)

    @property
    def is_calibrated(self) -> bool:
        return self._matrix is not None and self._reproj_error < _REPROJ_MAX_PX

    def transform(self, u: float, v: float) -> tuple[float, float]:
        """像素 → 世界坐标 (mm)。未标定时抛 RuntimeError。"""
        if self._matrix is None:
            raise RuntimeError(f"HomographyModel({self.waypoint}) 未标定，无法执行坐标变换")
        pt = np.array([[[u, v]]], dtype=np.float64)
        result = cv2.perspectiveTransform(pt, self._matrix)
        return (float(result[0, 0, 0]), float(result[0, 0, 1]))

    def transform_angle(self, corners_px: list[tuple[float, float]]) -> float:
        """4 角点像素 → 世界系角度（度）。取最长边方向。"""
        world_pts = [self.transform(u, v) for u, v in corners_px]
        # 取第一条边（corners[0] → corners[1]）的方向
        dx = world_pts[1][0] - world_pts[0][0]
        dy = world_pts[1][1] - world_pts[0][1]
        return math.degrees(math.atan2(dy, dx))

    def calibrate(self, point_pairs: list[tuple[tuple[float, float], tuple[float, float]]]) -> float:
        """从点对计算 homography。返回重投影误差 (px)。

        point_pairs: [((u_px, v_px), (x_mm, y_mm)), ...]
        """
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装")
        src = np.array([p[0] for p in point_pairs], dtype=np.float64)
        dst = np.array([p[1] for p in point_pairs], dtype=np.float64)
        matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
        if matrix is None:
            raise RuntimeError("findHomography 失败：点对不足或共线")
        self._matrix = matrix
        self._point_count = len(point_pairs)

        # 计算重投影误差
        projected = cv2.perspectiveTransform(src.reshape(-1, 1, 2), matrix).reshape(-1, 2)
        errors = np.linalg.norm(projected - dst, axis=1)
        self._reproj_error = float(np.mean(errors))
        return self._reproj_error

    def save(self, base_dir: Path | str = _CALIB_DIR) -> None:
        base = Path(base_dir)
        base.mkdir(parents=True, exist_ok=True)
        data = {
            "waypoint": self.waypoint,
            "height": self.height,
            "matrix": self._matrix.tolist() if self._matrix is not None else None,
            "calibrated_at": self._calibrated_at,
            "point_count": self._point_count,
            "reprojection_error_px": round(self._reproj_error, 3),
            "calibration_pose": list(self.calibration_pose) if self.calibration_pose else None,
        }
        (base / f"{self.waypoint}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self, base_dir: Path | str = _CALIB_DIR) -> bool:
        path = Path(base_dir) / f"{self.waypoint}.json"
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("matrix") is None:
                return False
            self._matrix = np.array(data["matrix"], dtype=np.float64)
            self._reproj_error = data.get("reprojection_error_px", 99.0)
            self._point_count = data.get("point_count", 0)
            self._calibrated_at = data.get("calibrated_at", "")
            pose = data.get("calibration_pose")
            self.calibration_pose = tuple(pose) if pose else None
            return True
        except (json.JSONDecodeError, KeyError, ValueError):
            return False
