"""视觉调试路由（/api/debug/vision/*）。

从 gui/debug_routes.py 迁入（逻辑原样保留），统一归 debug 子包管理。
与业务路由完全独立：只读调用 VisionService 公开方法，不改业务状态。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer


class DebugDetectRequest(BaseModel):
    color: str  # 中文（红）或英文（RED），六色之一
    waypoint: str | None = None  # 观察位；给了且该位有颜色档案时按档案检测


def create_vision_router(gui: GuiServer) -> APIRouter:
    """创建视觉调试路由。所有端点在 Agent 未启动时返回 503。"""
    router = APIRouter(prefix="/vision")

    def _ctx():
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        return gui._orchestrator.ctx

    @router.post("/probe")
    async def vision_probe():
        """视觉探活：真实收发往返（协议 4.3 非法命令回执，无副作用）。"""
        ok = await _ctx().vision.probe()
        return {"ok": ok, "msg": "已连接（探活通过）" if ok else "未连接（无法与 VM 通信）"}

    @router.post("/detect")
    async def vision_detect(req: DebugDetectRequest):
        """检测指定颜色：OpenCV 模式走本地检测（带颜色档案），VM 模式走 VM 协议。"""
        ctx = _ctx()
        if ctx.config.vision_backend == "opencv":
            import asyncio

            import cv2

            backend = ctx.vision.opencv_backend
            if backend is None:
                raise HTTPException(status_code=500, detail="vision_backend=opencv 但后端不是 OpenCVDetectBackend")
            try:
                image_path = await ctx.vision.capture_task_card()
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
            if not image_path:
                raise HTTPException(status_code=502, detail="拍照后未等到新图片")
            image = await asyncio.to_thread(cv2.imread, image_path)
            if image is None:
                raise HTTPException(status_code=502, detail=f"无法读取图像: {image_path}")
            detections, profile_state = await asyncio.to_thread(backend.detect_pixels, image, req.color, req.waypoint)

            objects = []
            for detection in detections:
                item = {
                    "x": detection["center_u"],
                    "y": detection["center_v"],
                    "angle": detection.get("angle_deg", 0),
                    "corners_px": detection.get("corners_px", []),
                }
                objects.append(item)
            return {
                "ok": True,
                "color": req.color,
                "color_profile": profile_state,
                "image_filename": Path(image_path).name,
                "not_found": len(detections) == 0,
                "objects": objects,
            }
        try:
            result = await ctx.vision.detect_raw(req.color)
        except ConnectionError as exc:
            raise HTTPException(status_code=502, detail=f"VM 通信失败: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "ok": True,
            "color": result.command,
            "not_found": result.not_found,
            "objects": [{"x": o.x, "y": o.y, "angle": o.angle} for o in result.objects],
        }

    @router.post("/capture")
    async def vision_capture():
        """触发 CAPTURE 拍照，返回新照片文件名（00_*.jpeg）。"""
        try:
            path = await _ctx().vision.capture_task_card()
        except ConnectionError as exc:
            raise HTTPException(status_code=502, detail=f"VM 通信失败: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not path:
            raise HTTPException(status_code=502, detail="拍照后未等到新图片")
        return {"ok": True, "filename": Path(path).name}

    return router
