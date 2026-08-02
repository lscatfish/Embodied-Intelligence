"""PC 语音服务 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.ops import speech_env
from embodied_agent.gui.server import GuiServer


class SpeechEnvUpdateRequest(BaseModel):
    wakeup_engine: str


def create_speech_router(gui: GuiServer) -> APIRouter:
    """创建语音服务生命周期与环境配置路由。"""
    router = APIRouter()

    @router.get("/speech/status")
    async def speech_status():
        return await asyncio.to_thread(gui.speech_service.status)

    @router.post("/speech/start")
    async def speech_start():
        return await asyncio.to_thread(gui.speech_service.start)

    @router.post("/speech/stop")
    async def speech_stop():
        return await asyncio.to_thread(gui.speech_service.stop)

    @router.get("/speech/env")
    async def speech_env_get():
        return {
            "ok": True,
            "wakeup_engine": speech_env.read_wakeup_engine(),
            "readiness": speech_env.engine_readiness(),
        }

    @router.post("/speech/env")
    async def speech_env_update(req: SpeechEnvUpdateRequest):
        try:
            speech_env.update_wakeup_engine(req.wakeup_engine)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    return router
