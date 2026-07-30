"""Debug 路由聚合（/api/debug/*）。

机械臂调试端点统一在此挂载。
所有端点在 Agent 未启动时返回 503。
"""

from __future__ import annotations

from fastapi import APIRouter

from embodied_agent.config import AppConfig
from embodied_agent.debug.arm_routes import create_arm_router
from embodied_agent.gui.server import GuiServer


def create_debug_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建 Debug 路由（仅机械臂手动调试）。config：/limits 读写的 AppConfig 活引用。"""
    router = APIRouter(prefix="/api/debug")
    router.include_router(create_arm_router(gui, config))
    return router
