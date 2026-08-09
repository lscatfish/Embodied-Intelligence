"""Agent、配置与点位 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.config_committer import ConfigApplyError, ConfigPatchError, ConfigPersistError
from embodied_agent.gui.server import GuiServer


class ConfigUpdateRequest(BaseModel):
    data: dict


class WaypointCaptureRequest(BaseModel):
    name: str
    note: str = ""


class WaypointCreateRequest(BaseModel):
    name: str
    note: str = ""


class WaypointGotoRequest(BaseModel):
    name: str


class WaypointNoteRequest(BaseModel):
    name: str
    note: str


class WaypointPinRequest(BaseModel):
    name: str
    pinned: bool


class TextCommandRequest(BaseModel):
    text: str


def _spawn_background(coro) -> None:
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda running: running.exception() if not running.cancelled() else None)


def create_agent_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建 Agent 控制、配置和点位路由。"""
    router = APIRouter()

    @router.get("/config")
    async def get_config():
        return config.to_groups()

    @router.post("/config")
    async def update_config(req: ConfigUpdateRequest):
        try:
            result = await gui.commit_config(req.data)
        except ConfigPatchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ConfigApplyError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ConfigPersistError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"ok": True, "restart_required": list(result.restart_required)}

    @router.get("/waypoints")
    async def get_waypoints():
        return gui.waypoints.list_all()

    @router.post("/waypoints/capture")
    async def capture_waypoint(req: WaypointCaptureRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui.robot_get_pose()
        gui.waypoints.set(req.name, pose, req.note)
        gui.push_waypoint_update(req.name, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/waypoints/create")
    async def create_waypoint(req: WaypointCreateRequest):
        gui.waypoints.create(req.name, req.note)
        return {"ok": True}

    @router.post("/waypoints/goto")
    async def goto_waypoint(req: WaypointGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.name)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在")
        await gui.robot_move_to(pose)
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        try:
            gui.waypoints.delete(name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True}

    @router.post("/waypoints/note")
    async def update_waypoint_note(req: WaypointNoteRequest):
        try:
            gui.waypoints.update_note(req.name, req.note)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在") from None
        return {"ok": True}

    @router.post("/waypoints/pin")
    async def pin_waypoint(req: WaypointPinRequest):
        try:
            gui.waypoints.set_pinned(req.name, req.pinned)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在") from None
        return {"ok": True, "name": req.name, "pinned": req.pinned}

    @router.post("/text_command")
    async def text_command(req: TextCommandRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        _spawn_background(gui.handle_text_command(req.text))
        return {"ok": True}

    @router.post("/task/abort")
    async def abort_task():
        if gui.agent_running:
            _spawn_background(gui.handle_stop())
        return {"ok": True}

    @router.post("/precheck")
    async def precheck():
        return {"items": await gui._run_precheck()}

    @router.get("/service_status")
    async def service_status():
        return {"items": await gui.get_service_status()}

    return router
