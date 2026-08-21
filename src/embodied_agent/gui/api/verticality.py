"""吸盘垂直度标定 REST adapter（issue #268 / #254；#672 期 3 序列引擎形态）。

会话经通用步骤端点驱动（``step/{step_id}/prepare|confirm|skip``；jogging 单步
必需、confirm 单次解算落盘）；旁路端点 start / jog / cancel / end /
resolve-recovery 与删除校正端点保留独立（#672 裁决 3/4）。旧 ``session/confirm``
端点已删（裁决 2 无兼容期）。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.verticality_session import (
    VerticalityCalibrationError,
    VerticalityCalibrationService,
)


class VerticalityStartRequest(BaseModel):
    scene_confirmed: bool


class VerticalityJogRequest(BaseModel):
    axis: str
    direction: int
    rotation_step_deg: float = 0.5


def create_verticality_router(service: VerticalityCalibrationService) -> APIRouter:
    router = APIRouter(prefix="/verticality")

    def _raise(exc: VerticalityCalibrationError) -> None:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason": exc.reason, "message": exc.detail},
        ) from exc

    @router.get("")
    async def verticality_status():
        return await asyncio.to_thread(service.status_view)

    @router.get("/session")
    async def verticality_session_view():
        """会话全量状态 + 序列聚合（``{sequence: [{id, label, state}], current, view}``，#672 期 3）。"""
        return await asyncio.to_thread(service.status_view)

    @router.post("/session/start")
    async def verticality_start(req: VerticalityStartRequest):
        try:
            return await service.start(scene_confirmed=req.scene_confirmed)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/jog")
    async def verticality_jog(req: VerticalityJogRequest):
        try:
            return await service.jog(
                axis=req.axis,
                direction=req.direction,
                rotation_step_deg=req.rotation_step_deg,
            )
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/prepare")
    async def verticality_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；jogging 步为人工点动就位，缺省无操作。"""
        try:
            return await service.prepare_step(step_id, payload)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/confirm")
    async def verticality_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；jogging 步无载荷 confirm 即解算落盘。"""
        try:
            return await service.confirm_step(step_id, payload)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/skip")
    async def verticality_step_skip(step_id: str):
        """跳过当前可选步骤（verticality 单步为必需，400 拒绝）。"""
        try:
            return await service.skip_step(step_id)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.delete("/correction")
    async def verticality_delete_correction(confirmed: bool = False):
        try:
            return await service.delete_stored_correction(confirmed=confirmed)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/cancel")
    async def verticality_cancel():
        try:
            return await service.cancel()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/end")
    async def verticality_end():
        try:
            return await service.end()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/resolve-recovery")
    async def verticality_resolve_recovery():
        try:
            return await service.resolve_recovery()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    return router


__all__ = ["create_verticality_router"]
