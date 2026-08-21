"""标定会话共享的拍照与检测原语（issue #649 模块拆分后 homography_sweep 与 plane_session 共用）。

CAPTURE 与帧检测的编排两处会话共用，抽到本模块单点实现，避免跨模块复制工具函数
（tests/AGENTS.md「同一功能禁止重复实现」纪律）。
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


async def detect_frame(detection: DetectionService, image, color: str, waypoint: str, *, vision_backend: str):
    """统一帧检测：OpenCV 模式仅档案策略（无档案回退默认）；VM 模式纯默认阈值。"""
    policy = SearchPolicy.PROFILE_THEN_DEFAULT if vision_backend == "opencv" else SearchPolicy.DEFAULT_ONLY
    return await asyncio.to_thread(detection.detect, image, color, waypoint, policy=policy)


__all__ = ["CaptureError", "capture_task_card", "detect_frame"]
