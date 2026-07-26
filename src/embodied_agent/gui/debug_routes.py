"""Debug 页 REST API 路由（/api/debug/*）。模块级单独调试，issue #21。

与业务路由（gui/routes.py）完全独立：只读调用各服务对象的公开方法，
不改任何业务状态。第一期限视觉模块；机械臂/语音/AI 卡片后续期在此扩展。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer


class DebugDetectRequest(BaseModel):
    color: str  # 中文（红）或英文（RED），六色之一


def create_debug_router(gui: GuiServer) -> APIRouter:
    """创建 Debug 路由。所有端点在 Agent 未启动时返回 503。"""
    router = APIRouter(prefix="/api/debug")

    def _ctx():
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        return gui._orchestrator.ctx

    @router.post("/vision/probe")
    async def vision_probe():
        """视觉探活：真实收发往返（协议 4.3 非法命令回执，无副作用）。"""
        ok = await _ctx().vision.probe()
        return {"ok": ok, "msg": "已连接（探活通过）" if ok else "未连接（无法与 VM 通信）"}

    @router.post("/vision/detect")
    async def vision_detect(req: DebugDetectRequest):
        """检测指定颜色：OpenCV 模式走本地检测，VM 模式走 VM 协议。"""
        ctx = _ctx()
        if ctx.config.vision_backend == "opencv":
            import asyncio

            import cv2

            from embodied_agent.vision.opencv.detector import ColorDetector

            try:
                image_path = await ctx.vision.capture_task_card()
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
            if not image_path:
                raise HTTPException(status_code=502, detail="拍照后未等到新图片")
            image = await asyncio.to_thread(cv2.imread, image_path)
            if image is None:
                raise HTTPException(status_code=502, detail=f"无法读取图像: {image_path}")
            detector = ColorDetector()
            detections = await asyncio.to_thread(detector.detect, image, req.color)
            return {
                "ok": True,
                "color": req.color,
                "not_found": len(detections) == 0,
                "objects": [{"x": d["center_u"], "y": d["center_v"], "angle": d.get("angle", 0)} for d in detections],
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

    @router.post("/vision/capture")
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
