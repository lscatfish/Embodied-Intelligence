"""Debug 路由聚合（/api/debug/*）。

机械臂（arm_routes）+ 视觉（vision_routes）调试端点统一在此挂载。
所有端点在 Agent 未启动时返回 503。
"""

from __future__ import annotations

from fastapi import APIRouter

from embodied_agent.debug.arm_routes import create_arm_router
from embodied_agent.debug.vision_routes import create_vision_router
from embodied_agent.gui.server import GuiServer


def create_debug_router(gui: GuiServer) -> APIRouter:
    """创建 Debug 路由（聚合机械臂 + 视觉）。"""
    router = APIRouter(prefix="/api/debug")
    router.include_router(create_arm_router(gui))
    router.include_router(create_vision_router(gui))
    return router
