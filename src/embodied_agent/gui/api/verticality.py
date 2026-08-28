# SPDX-License-Identifier: Apache-2.0
"""吸盘垂直度标定 REST adapter（issue #268 / #254；#672 期 3 序列引擎形态）。

会话经通用步骤端点驱动（``step/{step_id}/prepare|confirm|skip``；jogging 单步
必需、confirm 单次解算落盘）；旁路端点 start / cancel / end / resolve-recovery
与删除校正端点保留独立（#672 裁决 3/4）。旧 ``session/confirm`` 端点已删
（裁决 2 无兼容期）；``session/jog`` 旁路端点已随前端切统一点动端点删除
（issue #667 期 4c，``POST /api/motion/jog {module: "verticality"}``）。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.verticality.session import (
    VerticalityCalibrationError,
    VerticalityCalibrationService,
)
from embodied_agent.gui.api.step_payload import validate_step_payload


class VerticalityStartRequest(BaseModel):
    scene_confirmed: bool


def create_verticality_router(service: VerticalityCalibrationService) -> APIRouter:
    router = APIRouter(prefix="/verticality")

    def _raise(exc: VerticalityCalibrationError) -> None:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason": exc.reason, "message": exc.detail},
        ) from exc

    @router.get("")
    async def verticality_status():
        """状态全量：会话字段 + 全局已落盘校正状态（idle 态展示删除入口等）。"""
        return await asyncio.to_thread(service.status_view)

    @router.get("/session")
    async def verticality_session_view():
        """会话视图 + 序列聚合（与 placement /session 契约对齐，issue #704）。"""
        return await asyncio.to_thread(service.session_view)

    @router.post("/session/start")
    async def verticality_start(req: VerticalityStartRequest):
        try:
            return await service.start(scene_confirmed=req.scene_confirmed)
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/prepare")
    async def verticality_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；jogging 步为人工点动就位，缺省无操作。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            return await service.prepare_step(step_id, body.model_dump(exclude_none=True))
        except VerticalityCalibrationError as exc:
            _raise(exc)

    @router.post("/session/step/{step_id}/confirm")
    async def verticality_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；jogging 步无载荷 confirm 即解算落盘。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            return await service.confirm_step(step_id, body.model_dump(exclude_none=True))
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
