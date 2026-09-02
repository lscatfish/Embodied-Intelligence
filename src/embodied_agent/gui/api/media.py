# SPDX-License-Identifier: Apache-2.0
"""图像、健康检查与日志读取 REST adapter。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from embodied_agent.config import AppConfig
from embodied_agent.gui.logs import reader as log_reader
from embodied_agent.gui.path_utils import resolve_within
from embodied_agent.gui.server import GuiServer


def create_media_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建图像预览、健康检查和历史日志路由。"""
    router = APIRouter()

    @router.get("/images")
    async def list_images():
        image_directory = Path(config.image_dir)
        if not image_directory.exists():
            return []
        files = sorted(
            (
                path
                for pattern in ("*.jpeg", "*.jpg")
                for path in image_directory.glob(pattern)
                if not path.name.startswith("_")
            ),
            key=lambda path: path.name,
            reverse=True,
        )
        return [path.name for path in files[:20]]

    @router.get("/task-image-preview")
    async def task_image_preview():
        """返回当前任务图片展示会话，不扫描图片目录。"""
        return gui.task_images.snapshot()

    @router.post("/camera/snapshot")
    async def camera_snapshot():
        ctx = gui.get_context()
        if ctx is None:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            path = await ctx.vision.capture_preview(config.image_dir)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
        if not path:
            raise HTTPException(status_code=502, detail="拍照后未等到新图片")
        return {"ok": True, "image_filename": Path(path).name}

    @router.get("/images/{filename}")
    async def get_image(filename: str, request: Request):
        image_path = resolve_within(config.image_dir, filename)
        if image_path is None or not image_path.exists():
            raise HTTPException(status_code=404, detail="图片不存在")
        stat = image_path.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304)
        return FileResponse(image_path, headers={"ETag": etag, "Cache-Control": "no-cache"})

    @router.get("/health")
    async def health():
        return {"ok": True, "state": gui.get_state()}

    @router.get("/logs/files")
    async def list_logs(source: str | None = None):
        if source is not None and source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"files": log_reader.list_log_files(config.log_dir, source)}

    @router.get("/logs/read")
    async def read_logs(source: str, file: str | None = None, tail: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"entries": log_reader.read_tail(config.log_dir, source, file, min(tail, 1000))}

    @router.get("/logs/read_before")
    async def read_logs_before(source: str, file: str, before_time: str, limit: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        # 整文件同步扫描卸载到线程池，避免阻塞事件循环（issue #1065）
        entries = await asyncio.to_thread(
            log_reader.read_before, config.log_dir, source, file, before_time, min(limit, 1000)
        )
        return {"entries": entries}

    return router
