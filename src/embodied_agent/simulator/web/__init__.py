"""仿真 Web 面板子包（issue #407）。

`app.create_panel_app(world, renderer)` 返回 FastAPI 应用：REST 快照/裁判操作 +
腕部相机 JPEG + 无构建纯静态 three.js 前端（static/）。uvicorn 启动归 CLI（issue #408）。
"""

from embodied_agent.simulator.web.app import (
    PANEL_DEFAULT_HOST,
    PANEL_DEFAULT_PORT,
    create_panel_app,
)

__all__ = [
    "PANEL_DEFAULT_HOST",
    "PANEL_DEFAULT_PORT",
    "create_panel_app",
]
