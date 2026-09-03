# SPDX-License-Identifier: Apache-2.0
"""颜色标定 REST adapter。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from embodied_agent.vision.opencv.color_profile import sample_color_region
from robot_protocol.colors import ZH_TO_EN, to_en


class ColorCaptureRequest(BaseModel):
    waypoint: str


class ColorSampleRequest(BaseModel):
    waypoint: str
    color: str
    image_filename: str
    corners_px: list[tuple[float, float]] | None = None
    rect: tuple[int, int, int, int] | None = None


class ColorSampleDeleteRequest(BaseModel):
    waypoint: str
    color: str
    index: int


_SIX_COLORS = set(ZH_TO_EN.values())
_MIN_SAMPLE_SATURATION = 20
_LOW_SAT_FLAG_THRESHOLD = 10


def create_color_calibration_router(gui: GuiServer, detection, image_dir: str | None) -> APIRouter:
    """创建颜色档案采样与管理路由。"""
    router = APIRouter()

    def _check_color_waypoint(waypoint: str) -> None:
        if gui.waypoints.get(waypoint) is None:
            raise HTTPException(status_code=400, detail=f"点位 {waypoint} 未示教，请先在点位与校核页示教")

    async def _read_calib_image(image_filename: str):
        import cv2

        name = Path(image_filename).name
        path = Path(image_dir or "./data/images") / name
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"图像不存在: {name}")
        image = await asyncio.to_thread(cv2.imread, str(path))
        if image is None:
            raise HTTPException(status_code=400, detail=f"无法读取图像: {name}")
        return image, name

    @router.post("/calibration/color/capture")
    async def color_capture(req: ColorCaptureRequest):
        _check_color_waypoint(req.waypoint)
        ctx = gui.get_context()
        if ctx is None:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        if not ctx.vision.color_calibration_available():
            raise HTTPException(status_code=400, detail="仅 OpenCV 视觉模式支持颜色标定")
        try:
            image_path = await ctx.vision.capture_task_card()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
        if not image_path:
            raise HTTPException(status_code=502, detail="拍照后未等到新图片")
        image, _ = await _read_calib_image(Path(image_path).name)

        candidates = await asyncio.to_thread(detection.find_candidates, image, req.waypoint)
        store = detection.color_profiles
        return {
            "ok": True,
            "image_filename": Path(image_path).name,
            "color_profile": "calibrated" if store.has_profile(req.waypoint) else "default",
            # 前端 ColorCalibView 契约字段（#1333 强类型候选在 REST 边界序列化）
            "candidates": [
                {
                    "index": index,
                    "guessed_color": candidate.color,
                    "center_u": candidate.center_px[0],
                    "center_v": candidate.center_px[1],
                    "area": candidate.area_px,
                    "corners_px": candidate.corners_px,
                }
                for index, candidate in enumerate(candidates)
            ],
        }

    @router.post("/calibration/color/sample")
    async def color_sample(req: ColorSampleRequest):
        _check_color_waypoint(req.waypoint)
        color_en = to_en(req.color)
        if color_en not in _SIX_COLORS:
            raise HTTPException(status_code=400, detail=f"未知颜色: {req.color}（六色之一）")
        image, _ = await _read_calib_image(req.image_filename)

        import numpy as np

        contour = np.array(req.corners_px, dtype=np.int32) if req.corners_px else None
        try:
            sample = await asyncio.to_thread(sample_color_region, image, contour=contour, rect=req.rect)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        warning = None
        if sample.median_hsv is not None and sample.median_hsv[1] < _MIN_SAMPLE_SATURATION:
            warning = (
                f"采样区域饱和度中位数偏低（S={sample.median_hsv[1]} < {_MIN_SAMPLE_SATURATION}），"
                "可能框到了白边/阴影/灰面；样本已保存，如检测异常请删除后重新框选彩色区域"
            )
        store = detection.color_profiles
        store.add_sample(req.waypoint, color_en, sample)
        store.reload(req.waypoint)
        count = len(store.list_samples(req.waypoint, color_en))
        gui.logger.log(
            "calibration",
            "color_sample",
            f"颜色标定采样: {req.waypoint}/{color_en}，面积 {sample.area:.0f}px²（第 {count} 个样本）",
        )
        return {
            "ok": True,
            "color": color_en,
            "count": count,
            "sample": sample.to_dict(),
            "warning": warning,
        }

    @router.get("/calibration/color/profile/{waypoint}")
    async def color_profile_get(waypoint: str):
        store = detection.color_profiles
        colors = {}
        for color in sorted(_SIX_COLORS):
            samples = store.list_samples(waypoint, color)
            items = []
            for sample in samples:
                flags = []
                if any(color_range["S"][0] < _LOW_SAT_FLAG_THRESHOLD for color_range in sample.ranges):
                    flags.append("low_saturation")
                items.append({**sample.to_dict(), "flags": flags})
            colors[color] = {"count": len(samples), "samples": items}
        return {
            "waypoint": waypoint,
            "color_profile": "calibrated" if store.has_profile(waypoint) else "default",
            "colors": colors,
        }

    @router.delete("/calibration/color/sample")
    async def color_sample_delete(req: ColorSampleDeleteRequest):
        store = detection.color_profiles
        if not store.delete_sample(req.waypoint, to_en(req.color), req.index):
            raise HTTPException(status_code=404, detail=f"样本不存在: {req.waypoint}/{req.color}[{req.index}]")
        store.reload(req.waypoint)
        return {"ok": True}

    return router
