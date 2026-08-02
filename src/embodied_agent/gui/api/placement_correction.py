"""放置校正 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.placement_session import PlacementCorrectionError, PlacementCorrectionService


class PlacementStartRequest(BaseModel):
    block_color: str
    tray_color: str
    scene_confirmed: bool


class PlacementJogRequest(BaseModel):
    axis: str
    direction: int
    translation_step_mm: float = 0.5
    rotation_step_deg: float = 0.5


class PlacementSettingsRequest(BaseModel):
    approach_margin_mm: float


class SampleActivationRequest(BaseModel):
    active: bool
    force: bool = False


class PlacementEndRequest(BaseModel):
    recovery_confirmed: bool = False


def create_placement_correction_router(service: PlacementCorrectionService) -> APIRouter:
    router = APIRouter(prefix="/placement-correction")

    def _raise(exc: PlacementCorrectionError) -> None:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason": exc.reason, "message": exc.detail},
        ) from exc

    @router.get("")
    async def placement_status():
        return await asyncio.to_thread(service.status_view)

    @router.put("/settings")
    async def placement_settings(req: PlacementSettingsRequest):
        try:
            return await service.set_approach_margin(req.approach_margin_mm)
        except (PlacementCorrectionError, ValueError) as exc:
            if isinstance(exc, PlacementCorrectionError):
                _raise(exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/session/start")
    async def placement_start(req: PlacementStartRequest):
        try:
            return await service.start(
                block_color=req.block_color,
                tray_color=req.tray_color,
                scene_confirmed=req.scene_confirmed,
            )
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/jog")
    async def placement_jog(req: PlacementJogRequest):
        try:
            return await service.jog(
                axis=req.axis,
                direction=req.direction,
                translation_step_mm=req.translation_step_mm,
                rotation_step_deg=req.rotation_step_deg,
            )
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/confirm")
    async def placement_confirm():
        try:
            return await service.confirm()
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/cancel")
    async def placement_cancel():
        try:
            return await service.cancel()
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/continue")
    async def placement_continue():
        try:
            return await service.continue_session()
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/end")
    async def placement_end(req: PlacementEndRequest = PlacementEndRequest()):
        try:
            return await service.end_session(recovery_confirmed=req.recovery_confirmed)
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/samples/{sample_id}/activation")
    async def placement_sample_activation(sample_id: str, req: SampleActivationRequest):
        try:
            sample = await service.set_sample_activation(sample_id, active=req.active, force=req.force)
            return {"ok": True, "sample": sample.to_dict(), "status": await asyncio.to_thread(service.status_view)}
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.delete("/samples/{sample_id}")
    async def placement_sample_delete(sample_id: str, confirmed: bool = False):
        try:
            await service.delete_sample(sample_id, confirmed=confirmed)
            return {"ok": True, "status": await asyncio.to_thread(service.status_view)}
        except PlacementCorrectionError as exc:
            _raise(exc)

    return router


__all__ = ["create_placement_correction_router"]
