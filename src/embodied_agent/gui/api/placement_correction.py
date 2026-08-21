"""放置校正 REST adapter（#672 期 3 序列引擎形态）。

会话经通用步骤端点驱动（``step/{step_id}/prepare|confirm|skip``；automatic 步由
start 内部驱动、manual 步 confirm 落样本，两步均必需）；旁路端点 start / jog /
cancel / continue / end 与 samples 系列保留独立（#672 裁决 3/4）。旧
``session/confirm`` 端点已删（裁决 2 无兼容期）。
"""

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

    @router.get("/session")
    async def placement_session_view():
        """会话全量状态 + 序列聚合（``{sequence: [{id, label, state}], current, view}``，#672 期 3）。"""
        return await asyncio.to_thread(service.session_view)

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

    @router.post("/session/step/{step_id}/prepare")
    async def placement_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；automatic 步由 start 驱动、
        manual 步 jog 旁路就位，两步均为基类缺省无操作。"""
        try:
            return await service.prepare_step(step_id, payload)
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/confirm")
    async def placement_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；manual 步无载荷 confirm 即
        指纹防护 + 样本落盘 + 释放 + 完成（序列完成清 marker 释放 gate）。"""
        try:
            return await service.confirm_step(step_id, payload)
        except PlacementCorrectionError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/skip")
    async def placement_step_skip(step_id: str):
        """跳过当前可选步骤（placement 两步均为必需，400 拒绝）。"""
        try:
            return await service.skip_step(step_id)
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
            sample = await service.set_sample_activation(sample_id, active=req.active)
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
