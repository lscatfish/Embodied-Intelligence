"""吸盘垂直度标定 REST adapter（issue #268 / #254）。"""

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

    @router.post("/session/confirm")
    async def verticality_confirm():
        try:
            return await service.confirm()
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
