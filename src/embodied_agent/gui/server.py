"""GuiServer：FastAPI + Socket.IO 后端。"""

from __future__ import annotations

import socketio

from embodied_agent.agent.state import AgentState
from embodied_agent.config import AppConfig
from embodied_agent.gui.logger import AgentLogger
from embodied_agent.gui.waypoint import WaypointManager


class GuiServer:
    """Web GUI 服务端。FastAPI + Socket.IO。"""

    def __init__(self, config: AppConfig):
        self.config = config
        self.waypoints = WaypointManager(config.waypoint_file)
        self.logger = AgentLogger(config.log_dir, gui=self)
        self.sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins="*")
        self._orchestrator = None

    def set_orchestrator(self, orchestrator) -> None:
        """注入 AgentOrchestrator（避免循环依赖）。"""
        self._orchestrator = orchestrator

    # ─── 推送（Agent 调用） ───

    async def push_state(self, state: AgentState) -> None:
        await self.sio.emit("state.update", {"state": state.value})

    def push_log(self, entry: dict) -> None:
        """同步推送日志（从 AgentLogger 调用）。"""
        import asyncio
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.sio.emit("log.entry", entry))
        except RuntimeError:
            pass

    async def push_progress(self, step: int, total: int, info: str = "") -> None:
        await self.sio.emit("robot.progress", {"step": step, "total": total, "info": info})

    async def push_image(self, path: str) -> None:
        await self.sio.emit("image.new", {"path": path})

    async def push_waypoint_update(self, name: str, pose_dict: dict) -> None:
        await self.sio.emit("waypoint.update", {"name": name, "pose": pose_dict})

    # ─── Socket.IO 事件（前端 → 后端） ───

    def _register_events(self) -> None:
        @self.sio.event
        async def connect(sid, environ):
            await self.sio.emit("state.update", {"state": self._orchestrator.state.value if self._orchestrator else "idle"})

        @self.sio.event
        async def task_abort(sid):
            if self._orchestrator:
                await self._orchestrator.handle_stop()

        @self.sio.event
        async def precheck_run(sid):
            results = await self._run_precheck()
            await self.sio.emit("precheck.result", {"items": results})

    async def _run_precheck(self) -> list[dict]:
        """执行预检。"""
        items = []
        if self._orchestrator:
            robot = self._orchestrator.robot
            robot_msg = "已连接" if robot.is_connected else "等待连接（PC为服务端，需核对Lua脚本SERVER_IP指向本机）"
            items.append({"name": "机器人", "ok": robot.is_connected, "msg": robot_msg})
            vision = self._orchestrator.vision
            items.append({"name": "视觉", "ok": vision.is_connected, "msg": "已连接" if vision.is_connected else "未连接"})
        return items
