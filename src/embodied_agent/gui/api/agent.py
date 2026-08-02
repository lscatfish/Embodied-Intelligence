"""Agent、配置与点位 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.agent.tasks.color_recognition_debug import DebugSessionError, DebugSessionPrecheckError
from embodied_agent.config import AppConfig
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


class TextCommandRequest(BaseModel):
    text: str


class ColorRecognitionStepRequest(BaseModel):
    block_color: str
    target_color: str


class ColorRecognitionSessionRequest(BaseModel):
    steps: list[ColorRecognitionStepRequest]
    scene_reset_confirmed: bool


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
        changed = {key for key, value in req.data.items() if str(getattr(config, key, None)) != str(value)}
        config.update(req.data)
        config.save()
        restart_required = await gui.apply_config(changed)
        return {"ok": True, "restart_required": restart_required}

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

    @router.get("/color-recognition/session")
    async def color_recognition_session():
        return gui.get_color_recognition_debug_session()

    @router.post("/color-recognition/session")
    async def color_recognition_session_create(req: ColorRecognitionSessionRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.create_color_recognition_debug_session(
                [step.model_dump() for step in req.steps],
                scene_reset_confirmed=req.scene_reset_confirmed,
            )
        except DebugSessionPrecheckError as exc:
            raise HTTPException(
                status_code=412,
                detail={"reason": exc.reason, "message": str(exc), "items": exc.items},
            ) from exc
        except DebugSessionError as exc:
            status = 409 if exc.reason in {"session_active", "task_busy"} else 400
            raise HTTPException(
                status_code=status,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    @router.post("/color-recognition/session/next")
    async def color_recognition_session_next():
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.run_next_color_recognition_debug_step()
        except DebugSessionError as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    @router.post("/color-recognition/session/reset")
    async def color_recognition_session_reset():
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.reset_color_recognition_debug_session()
        except DebugSessionError as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    @router.post("/precheck")
    async def precheck():
        return {"items": await gui._run_precheck()}

    @router.get("/service_status")
    async def service_status():
        return {"items": await gui.get_service_status()}

    return router
