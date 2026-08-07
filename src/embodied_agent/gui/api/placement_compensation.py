"""放置自动补偿校正 REST adapter（issue #265）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.compensation_session import (
    DEFAULT_ROUNDS,
    CompensationSessionError,
    PlacementCompensationService,
)


class CompensationStartRequest(BaseModel):
    mode: str = "learn"
    rounds: int = DEFAULT_ROUNDS
    block_colors: list[str] | None = None
    tray_colors: list[str] | None = None


class CompensationLayersRequest(BaseModel):
    global_active: bool | None = None
    tray_active: bool | None = None
    xy_active: bool | None = None
    yaw_active: bool | None = None


def create_placement_compensation_router(service: PlacementCompensationService) -> APIRouter:
    router = APIRouter(prefix="/placement-compensation")

    def _raise(exc: CompensationSessionError) -> None:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason": exc.reason, "message": exc.detail},
        ) from exc

    @router.get("")
    async def compensation_status():
        return service.session_view()

    @router.get("/precheck")
    async def compensation_precheck():
        try:
            return await service.precheck()
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/session/start")
    async def compensation_start(req: CompensationStartRequest):
        try:
            return await service.start(
                mode=req.mode,
                rounds=req.rounds,
                block_colors=req.block_colors,
                tray_colors=req.tray_colors,
            )
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/session/confirm-reset")
    async def compensation_confirm_reset():
        try:
            return await service.confirm_reset()
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/session/cancel")
    async def compensation_cancel():
        try:
            return await service.cancel()
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/session/resolve-recovery")
    async def compensation_resolve_recovery():
        try:
            return await service.resolve_recovery()
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/session/dismiss")
    async def compensation_dismiss():
        try:
            return await service.dismiss()
        except CompensationSessionError as exc:
            _raise(exc)

    @router.put("/layers")
    async def compensation_layers(req: CompensationLayersRequest):
        try:
            state = service.set_layers(
                global_active=req.global_active,
                tray_active=req.tray_active,
                xy_active=req.xy_active,
                yaw_active=req.yaw_active,
            )
            return {"ok": True, "experience": _experience_view(service), "state_flags": _flags(state)}
        except CompensationSessionError as exc:
            _raise(exc)

    @router.post("/experience/reset")
    async def compensation_reset_experience():
        try:
            state = service.reset_experience()
            return {"ok": True, "experience": _experience_view(service), "state_flags": _flags(state)}
        except CompensationSessionError as exc:
            _raise(exc)

    def _experience_view(svc: PlacementCompensationService) -> dict:
        return svc.session_view()["experience"]

    def _flags(state: dict) -> dict:
        return {
            "global_active": state["global_active"],
            "tray_active": state["tray_active"],
            "xy_active": state["xy_active"],
            "yaw_active": state["yaw_active"],
        }

    return router


__all__ = ["create_placement_compensation_router"]
