# SPDX-License-Identifier: Apache-2.0
"""吸盘工具标定 REST adapter（issue #735：杯尖偏心双触，从相机标定序列拆出）。

会话经通用步骤端点驱动（``step/{step_id}/prepare|confirm|skip``；tip 单步可选——
prepare/confirm 带 ``{"side": "pos"|"neg"}``，双触齐自动完成并落盘发布；skip 显式
置零发布）；旁路端点 start / cancel / end 与删除偏心端点保留独立（#672 裁决 3/4
同构）。会话点动走统一端点 ``POST /api/motion/jog {module: "tool"}``（仅平移，
z 向贴合修正）。hub 激活/释放在路由层（homography 先例——无 marker 恢复态，
服务侧不需要自持 hub）。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.tool.session import ToolCalibrationError, ToolCalibrationService
from embodied_agent.gui.api.step_payload import validate_step_payload
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.motion_hub import MotionBusyError
from robot_protocol.waypoint_names import TARGET_AREA_OBS


class ToolStartRequest(BaseModel):
    waypoint: str = TARGET_AREA_OBS  # 双触观察位（rz 基准与 anchor z 校验基准）


def create_tool_router(gui: GuiServer, service: ToolCalibrationService) -> APIRouter:
    router = APIRouter(prefix="/tool")

    def _raise(exc: ToolCalibrationError) -> None:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    def _deactivate() -> None:
        gui.motion_hub.deactivate("tool")

    @router.get("")
    async def tool_status():
        """状态全量：会话字段 + 全局已落盘偏心状态（idle 态展示删除入口等）。"""
        return await asyncio.to_thread(service.status_view)

    @router.get("/session")
    async def tool_session_view():
        """会话视图 + 序列聚合（与 verticality /session 契约对齐）。"""
        return await asyncio.to_thread(service.session_view)

    @router.post("/session/start")
    async def tool_start(req: ToolStartRequest):
        hub = gui.motion_hub
        already_owned = hub.active == "tool"
        try:
            hub.activate("tool")
            return await service.start(waypoint=req.waypoint)
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ToolCalibrationError as exc:
            if not already_owned:
                _deactivate()
            _raise(exc)

    @router.post("/session/step/{step_id}/prepare")
    async def tool_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点）；tip 双触 {"side": "pos"|"neg"}。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            return await service.prepare_step(step_id, body.model_dump(exclude_none=True))
        except ToolCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/confirm")
    async def tool_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点）；tip 带 {"side": ...} 记录一侧触摸，双触齐自动完成。"""
        body = validate_step_payload(payload)
        try:
            result = await service.confirm_step(step_id, body.model_dump(exclude_none=True))
        except ToolCalibrationError as exc:
            _raise(exc)
        if not service.is_active():
            _deactivate()  # 序列完成（w 落盘发布）→ 释放 hub 激活
        return result

    @router.post("/session/step/{step_id}/skip")
    async def tool_step_skip(step_id: str):
        """跳过当前可选步骤：显式发布 w=None（置零缺省回退）。"""
        try:
            result = await service.skip_step(step_id)
        except ToolCalibrationError as exc:
            _raise(exc)
        if not service.is_active():
            _deactivate()
        return result

    @router.delete("/eccentricity")
    async def tool_delete_eccentricity(confirmed: bool = False):
        try:
            return await service.delete_stored_eccentricity(confirmed=confirmed)
        except ToolCalibrationError as exc:
            _raise(exc)

    @router.post("/session/cancel")
    async def tool_cancel():
        result = await service.cancel()
        _deactivate()
        return result

    @router.post("/session/end")
    async def tool_end():
        try:
            return await service.end()
        except ToolCalibrationError as exc:
            _raise(exc)

    return router


__all__ = ["create_tool_router"]
