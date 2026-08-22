"""标定会话共享的拍照与检测原语（issue #649 模块拆分后 homography_sweep 与 plane_session 共用）。

CAPTURE 与帧检测的编排两处会话共用，抽到本模块单点实现，避免跨模块复制工具函数
（tests/AGENTS.md「同一功能禁止重复实现」纪律）。逐检测面积口径估高
（`estimate_touch_zs`）同时被平面标定会话与 OpenCV 后端解算复用。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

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

    两会话错误类（HomographySessionError / PlaneCalibrationError）构造签名同形
    ``（detail, status_code=...）``——错误转换在此单点实现，会话服务不再各自包
    try/except 包装。
    """
    try:
        return await capture_task_card(get_context)
    except CaptureError as exc:
        raise session_error(exc.detail, status_code=exc.status_code) from exc


async def detect_frame(detection: DetectionService, image, color: str, waypoint: str, *, vision_backend: str):
    """统一帧检测：OpenCV 模式仅档案策略（无档案回退默认）；VM 模式纯默认阈值。"""
    policy = SearchPolicy.PROFILE_THEN_DEFAULT if vision_backend == "opencv" else SearchPolicy.DEFAULT_ONLY
    return await asyncio.to_thread(detection.detect, image, color, waypoint, policy=policy)


async def estimate_touch_zs(model, detections: list[dict], capture_pose, size_mm: float) -> list[float | None]:
    """逐检测面积口径估平面接触 z（#639：掩码像素面积 + 质心二分反解），与 detections 平行返回。

    估高越界（ValueError，个别误识别轮廓）的检测返回 None——调用方跳过该检测、不中止
    整帧。平面标定会话（跨帧聚合）与 OpenCV 后端解算（估高后继续 transform）共用此
    单点实现，防跨模块复制「逐检测估高循环」。
    """
    estimates: list[float | None] = []
    for det in detections:
        try:
            estimates.append(
                await asyncio.to_thread(
                    model.estimate_plane_touch_z,
                    float(det["area"]),
                    (float(det["center_u"]), float(det["center_v"])),
                    capture_pose=capture_pose,
                    size_mm=size_mm,
                )
            )
        except ValueError:
            estimates.append(None)
    return estimates


__all__ = ["CaptureError", "capture_for_session", "capture_task_card", "detect_frame", "estimate_touch_zs"]
