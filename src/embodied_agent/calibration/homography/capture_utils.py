# SPDX-License-Identifier: Apache-2.0
"""标定会话共享的拍照与检测原语（issue #649 模块拆分后 homography/sweep 与 plane/session 共用）。

CAPTURE 与帧检测的编排两处会话共用，抽到本模块单点实现，避免跨模块复制工具函数
（tests/AGENTS.md「同一功能禁止重复实现」纪律）。逐检测面积口径估高原语
`estimate_touch_zs` 原在此处，issue #717 迁入 `vision/opencv/touch_estimate.py`
（随解算消费方归属 vision，平面标定会话经合法单向 calibration→vision 引用）。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable

from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy


class CaptureError(RuntimeError):
    """标定拍照基础设施错误（CAPTURE 失败 / 未等到新图）；REST 层转 502。"""

    def __init__(self, detail: str, *, status_code: int = 502):
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


async def capture_task_card(get_context: Callable) -> str:
    """统一标定拍照：经 get_context 取 vision 拍照能力并返回最新图路径。

    失败 / 空图抛 CaptureError（各会话服务转自己的业务错误，REST 层 502）。
    """
    ctx = get_context()
    try:
        image_path = await ctx.vision.capture_task_card()
    except Exception as exc:
        raise CaptureError(f"CAPTURE 失败: {exc}") from exc
    if not image_path:
        raise CaptureError("拍照后未等到新图片，请检查冒烟服务或 VM 连接")
    return image_path


async def capture_for_session(get_context: Callable, session_error: Callable) -> str:
    """统一标定拍照 + CaptureError 转会话业务错误（homography/plane 共用形态，#704）。

    两会话错误类（homography/errors.HomographySessionError / plane/session 的
    PlaneCalibrationError）构造签名同形 ``（detail, status_code=...）``——错误转换在
    此单点实现，会话服务不再各自包 try/except 包装。
    """
    try:
        return await capture_task_card(get_context)
    except CaptureError as exc:
        raise session_error(exc.detail, status_code=exc.status_code) from exc


async def detect_frame(detection: DetectionService, image, color: str, waypoint: str, *, vision_backend: str):
    """统一帧检测：OpenCV 模式仅档案策略（无档案回退默认）；VM 模式纯默认阈值。"""
    policy = SearchPolicy.PROFILE_THEN_DEFAULT if vision_backend == "opencv" else SearchPolicy.DEFAULT_ONLY
    return await asyncio.to_thread(detection.detect, image, color, waypoint, policy=policy)


def principal_point(image_size: tuple[int, int]) -> tuple[float, float]:
    """图像主点（光轴像素位置）——扫点/自检观察位把标定块构造性摆在主点附近。"""
    return (image_size[0] / 2.0, image_size[1] / 2.0)


def select_calibration_detection(
    detections: list[dict],
    *,
    image_size: tuple[int, int] | None = None,
    pixel_prior: tuple[float, float] | None = None,
    stage: str = "标定",
) -> dict:
    """标定链同色候选消歧（issue #1884）：像素先验就近，取代盲取 detections[0]。

    盲取按面积降序取首者——大杂波（如托盘槽位印刷框在倾斜/贴边视野下面积反超
    真块，#1882 e2e 实测解算偏 300mm）会赢。先验语义：

    - 扫点/自检：传 ``image_size`` → 先验 = 主点（观察位把块构造性摆在主点附近，
      这是扫点几何的构造保证）；
    - locate 雅可比迭代：传 ``pixel_prior`` = 上一帧块像素位置（帧间连续）；
      首帧无先验且多检 → 显式报错（对齐归中 ``_sole_target``「期望唯一」语义，
      宁可停线排除视野内同色干扰，不赌面积序）。

    单候选直通；零检出不在本函数职责（各调用方有业务文案）。
    """
    if len(detections) == 1:
        return detections[0]
    prior = pixel_prior
    if prior is None and image_size is not None:
        prior = principal_point(image_size)
    if prior is None:
        raise HomographySessionError(
            f"{stage}检测到 {len(detections)} 个同色候选且无像素先验（首帧）："
            "视野内存在同色干扰（如托盘印刷框），请排除后重试——不按面积序盲选"
        )
    return min(
        detections,
        key=lambda det: math.hypot(det["center_u"] - prior[0], det["center_v"] - prior[1]),
    )


__all__ = [
    "CaptureError",
    "capture_for_session",
    "capture_task_card",
    "detect_frame",
    "principal_point",
    "select_calibration_detection",
]
