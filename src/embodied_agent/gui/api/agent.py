# SPDX-License-Identifier: Apache-2.0
"""Agent、配置与点位 REST adapter。"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.config_committer import ConfigApplyError, ConfigPatchError, ConfigPersistError
from embodied_agent.gui.api.motion_control import require_motion_module
from embodied_agent.gui.logs.logger import AgentLogger
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS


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


class WaypointClearRequest(BaseModel):
    name: str


class TextCommandRequest(BaseModel):
    text: str


class DirectTaskStepRequest(BaseModel):
    """注入式命令单步（任务卡2 扁平四字段，与 AssemblyTask 同构）。"""

    seq: int
    block_color: str
    target_kind: Literal["tray", "block"]
    target_color: str


class DirectTaskRequest(BaseModel):
    """注入式命令（用户裁决 2026-09-30）：清单直给、零 AI/语音。"""

    steps: list[DirectTaskStepRequest]


def _spawn_background(coro, logger: AgentLogger) -> None:
    """派发后台任务；异常接入既有日志体系而非静默丢弃（issue #1066）。

    HTTP 端点语义是「请求已受理」而非「操作已成功」，后台异常无法同步回请求；
    静默丢弃会让赛事中止/语音指令失败无迹可寻。done_callback 读出异常后写一条
    error 日志：落 data/logs/，并经可见性策略推送到前端 log.entry（error 永不抑制）。
    """
    task = asyncio.create_task(coro)

    def _on_done(running: asyncio.Task) -> None:
        if running.cancelled():
            return
        exc = running.exception()
        if exc is not None:
            logger.log("gui", "background_task_error", f"后台任务异常: {exc!r}", level="error")

    task.add_done_callback(_on_done)


def create_agent_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建 Agent 控制、配置和点位路由。"""
    router = APIRouter()
    # 点位前往是 debug 语义的快捷移动：挂统一运动控制闸（issue #1062），与
    # Agent 任务/标定会话互斥——未激活/被他人占用 409（detail={"active","message"}）
    _debug_gate = [Depends(require_motion_module(gui.motion_hub))]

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
        all_waypoints = gui.waypoints.list_all()
        # 响应层标注内设标记（前端据此渲染清除/删除按钮），不改存储 schema；
        # 展示顺序锁为「内设位按模板定义序 → 用户自建位随后」，不依赖文件物理键序
        # （落盘原子写固定 sort_keys，issue #1030）
        ordered = [
            *[name for name in DEFAULT_WAYPOINTS if name in all_waypoints],
            *[name for name in all_waypoints if name not in DEFAULT_WAYPOINTS],
        ]
        return {name: {**all_waypoints[name], "builtin": gui.waypoints.is_builtin(name)} for name in ordered}

    @router.post("/waypoints/capture")
    async def capture_waypoint(req: WaypointCaptureRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui.robot_get_pose()
        gui.waypoints.set(req.name, pose, req.note)
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/waypoints/create")
    async def create_waypoint(req: WaypointCreateRequest):
        gui.waypoints.create(req.name, req.note)
        return {"ok": True}

    @router.post("/waypoints/goto", dependencies=_debug_gate)
    async def goto_waypoint(req: WaypointGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        # 收敛到 ManualMotion.goto_named（issue #1293）：查表 + 未示教守卫在服务内，
        # 点位缺失 KeyError→404（保留原口径）、未示教 ValueError→400（#1027 语义）
        try:
            await gui.robot_goto_waypoint(req.name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        # 子点位引用保护：被任务二观测站位配置引用的点位禁止经通用 DELETE 删除
        if name in gui.stations.sub_station_names():
            raise HTTPException(
                status_code=400,
                detail="该点位是任务二观测站位的补充观察点，请先在观测站位分组中移除",
            )
        try:
            gui.waypoints.delete(name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True}

    @router.post("/waypoints/clear")
    async def clear_waypoint(req: WaypointClearRequest):
        try:
            gui.waypoints.clear(req.name)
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
        _spawn_background(gui.handle_text_command(req.text), logger=gui.logger)
        return {"ok": True}

    @router.post("/task/direct")
    async def direct_task(req: DirectTaskRequest):
        """注入式命令：任务清单直给开跑（赛前调试与黑盒验证共用，AI/语音不参与）。

        不挂 require_motion_module 闸：agent 模块的运动枢纽激活发生在
        orchestrator._start_task 内部（注入前必未激活，挂闸即死锁）；占用
        仲裁由 _start_task 的 hub.activate 与外部会话守卫全权处理，与
        text_command 同语义。
        """
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        if not req.steps:
            raise HTTPException(status_code=422, detail="steps 不能为空")
        steps = [
            AssemblyTask(
                seq=s.seq,
                block_color=s.block_color,
                target_kind=s.target_kind,
                target_color=s.target_color,
            )
            for s in req.steps
        ]
        _spawn_background(gui.handle_direct_task(steps), logger=gui.logger)
        return {"ok": True, "task": "task2", "steps": len(steps)}

    @router.post("/task/abort")
    async def abort_task():
        if gui.agent_running:
            _spawn_background(gui.handle_stop(), logger=gui.logger)
        return {"ok": True}

    @router.post("/precheck")
    async def precheck():
        return {"items": await gui.run_precheck()}

    @router.get("/service_status")
    async def service_status():
        return {"items": await gui.get_service_status()}

    return router
