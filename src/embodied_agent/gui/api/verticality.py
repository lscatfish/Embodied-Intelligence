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


class VerticalityTipStartRequest(BaseModel):
    scene_confirmed: bool


class VerticalityTipJogRequest(BaseModel):
    axis: str
    direction: int
    translation_step_mm: float = 1.0
    rotation_step_deg: float = 1.0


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

    @router.post("/session/tip/start")
    async def verticality_tip_start(req: VerticalityTipStartRequest):
        try:
            return await service.start_tip_calibration(scene_confirmed=req.scene_confirmed)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/tip/jog")
    async def verticality_tip_jog(req: VerticalityTipJogRequest):
        try:
            return await service.tip_jog(
                axis=req.axis,
                direction=req.direction,
                translation_step_mm=req.translation_step_mm,
                rotation_step_deg=req.rotation_step_deg,
            )
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/tip/press")
    async def verticality_tip_press():
        try:
            return await service.tip_press()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/tip/confirm")
    async def verticality_tip_confirm():
        try:
            return await service.tip_confirm()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/tip/undo")
    async def verticality_tip_undo():
        try:
            return await service.tip_press_undo()
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.delete("/correction")
    async def verticality_delete_correction(confirmed: bool = False):
        try:
            return await service.delete_stored_correction(confirmed=confirmed)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.delete("/tool-tip")
    async def verticality_delete_tool_tip(confirmed: bool = False):
        try:
            return await service.delete_stored_tool_tip(confirmed=confirmed)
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
