"""Homography 纯数学模型：求解像素到世界坐标的映射。"""

from __future__ import annotations

import math

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]


def _fold_square_angle(angle_deg: float) -> float:
    """角度折叠到正方形对称的规范区间 [-45, 45)。"""
    return (angle_deg + 45.0) % 90.0 - 45.0


class HomographyModel:
    """单应性矩阵数学模型；不拥有标定层身份、文件存储或运行时生命周期。"""

    def __init__(self) -> None:
        self._matrix: np.ndarray | None = None
        self._reproj_error: float = 0.0
        self._point_count: int = 0

    @property
    def matrix(self) -> np.ndarray:
        """返回单应性矩阵副本；未完成求解时抛 RuntimeError。"""
        if self._matrix is None:
            raise RuntimeError("HomographyModel 尚未完成标定")
        return self._matrix.copy()

    @classmethod
    def from_matrix(
        cls,
        matrix: np.ndarray,
        *,
        reprojection_error: float = 0.0,
        point_count: int = 0,
    ) -> HomographyModel:
        """从已持久化的矩阵与质量指标恢复数学模型。"""
        model = cls()
        model._matrix = np.array(matrix, dtype=np.float64, copy=True)
        model._reproj_error = float(reprojection_error)
        model._point_count = int(point_count)
        return model

    @property
    def is_calibrated(self) -> bool:
        """是否已有可用矩阵。"""
        return self._matrix is not None

    @property
    def reprojection_error(self) -> float:
        """平均重投影误差（px）。"""
        return self._reproj_error

    @property
    def point_count(self) -> int:
        """求解使用的点对数。"""
        return self._point_count

    def transform(self, u: float, v: float) -> tuple[float, float]:
        """像素 → 世界坐标 (mm)。未标定时抛 RuntimeError。"""
        if self._matrix is None:
            raise RuntimeError("HomographyModel 未标定，无法执行坐标变换")
        point = np.array([[[u, v]]], dtype=np.float64)
        result = cv2.perspectiveTransform(point, self._matrix)
        return (float(result[0, 0, 0]), float(result[0, 0, 1]))

    def inverse_transform(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        """世界坐标 (mm) → 像素（单应逆映射）。未标定时抛 RuntimeError。"""
        if self._matrix is None:
            raise RuntimeError("HomographyModel 未标定，无法执行逆变换")
        point = np.array([[[x_mm, y_mm]]], dtype=np.float64)
        result = cv2.perspectiveTransform(point, np.linalg.inv(self._matrix))
        return (float(result[0, 0, 0]), float(result[0, 0, 1]))

    def transform_angle(self, corners_px: list[tuple[float, float]]) -> float:
        """4 角点像素 → 世界系规范角度（度，恒在 [-45, 45)）。

        正方形 90° 旋转对称：两对平行边各自向量平均得两个方向估计
        （v01−v23、v12−v30，对边相消即角点噪声对消），mod 90 折叠后用
        4θ 圆平均合成。minAreaRect 的 w/h 交换歧义（"第一条边"是哪条）
        在数学上消去，输出不再在 θ/θ+90° 间跳变——该跳变曾使抓取对正
        yaw 逐次掷硬币、吸盘不对称贴合把落点偏置旋转 90°（issue #261）。
        """
        world_pts = [self.transform(u, v) for u, v in corners_px]
        edge1 = (
            (world_pts[1][0] - world_pts[0][0]) - (world_pts[3][0] - world_pts[2][0]),
            (world_pts[1][1] - world_pts[0][1]) - (world_pts[3][1] - world_pts[2][1]),
        )
        edge2 = (
            (world_pts[2][0] - world_pts[1][0]) - (world_pts[0][0] - world_pts[3][0]),
            (world_pts[2][1] - world_pts[1][1]) - (world_pts[0][1] - world_pts[3][1]),
        )
        a1 = _fold_square_angle(math.degrees(math.atan2(edge1[1], edge1[0])))
        a2 = _fold_square_angle(math.degrees(math.atan2(edge2[1], edge2[0])))
        # 4θ 圆平均：折叠边界（±45°）附近直接算术平均会被回绕污染
        s = math.sin(math.radians(4 * a1)) + math.sin(math.radians(4 * a2))
        c = math.cos(math.radians(4 * a1)) + math.cos(math.radians(4 * a2))
        return _fold_square_angle(math.degrees(math.atan2(s, c)) / 4.0)

    def calibrate(self, point_pairs: list[tuple[tuple[float, float], tuple[float, float]]]) -> float:
        """从点对计算 Homography，返回平均重投影误差 (px)。"""
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装")
        src = np.array([pair[0] for pair in point_pairs], dtype=np.float64)
        dst = np.array([pair[1] for pair in point_pairs], dtype=np.float64)
        matrix, _ = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
        if matrix is None:
            raise RuntimeError("findHomography 失败：点对不足或共线")
        self._matrix = matrix
        self._point_count = len(point_pairs)
        projected = cv2.perspectiveTransform(src.reshape(-1, 1, 2), matrix).reshape(-1, 2)
        self._reproj_error = float(np.mean(np.linalg.norm(projected - dst, axis=1)))
        return self._reproj_error


__all__ = ["HomographyModel"]
