"""全局相机模型标定 REST adapter（issue #590）。

会话流程：start（锚定预备）→ anchor → sweep（多档 × 网格，逐点）→ review
（exclude/重扫）→ finish（求解 + 槽底帧，进入 table_wait）→ table（标定块
挪到源区台面后发布模型与平面存档）。层管理端点随用途层体系一并退役——
全场只有一个模型文件，status 展示其质量与存档。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.zones import CALIB_ZONE_KEYS, ZONE_KEYS
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.operation_gate import RobotOperationBusyError
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS


class HomographyStartRequest(BaseModel):
    waypoint: str = TARGET_AREA_OBS
    table_waypoint: str = SOURCE_AREA_OBS
    color: str = "RED"
    grid_step_mm: float = 40.0
    shape: str = "grid3x3"
    force: bool = False


class HomographySweepRequest(BaseModel):
    index: int | None = None


class HomographyExcludeRequest(BaseModel):
    index: int


def create_homography_router(
    gui: GuiServer,
    config: AppConfig,
    *,
    camera_model_store: CameraModelStore,
    robot,
    detection,
    motion=None,
    tool_tip_reader=None,
) -> APIRouter:
    """创建全局相机模型标定会话路由。

    camera_model_store 一律注入（issue #401 实例归一）：路由层不自建 store、
    不挂变更回调；「写入即通知」的订阅（vision 热更新/校正刷新/补偿刷新）
    全部在 cli 组合根注册。
    """
    router = APIRouter()

    sweep_service = HomographySweepService(
        robot=robot,
        waypoints=gui.waypoints,
        get_context=gui.get_context,
        detection=detection,
        config=config,
        motion=motion,
        logger=gui.logger,
        camera_model_store=camera_model_store,
        tool_tip_reader=tool_tip_reader,
    )

    def _release_gate() -> None:
        gate = getattr(gui, "robot_operation_gate", None)
        if gate is not None:
            gate.release("homography")

    @router.get("/calibration/homography/status")
    async def homography_status():
        """全局模型状态：是否已标定、质量指标与平面存档（分区视角：标定全场共享）。"""
        stored = await asyncio.to_thread(camera_model_store.load)
        calibrated = stored is not None
        payload = {
            "calibrated": calibrated,
            "reprojection_error_px": stored.model.quality.reprojection_error_px if calibrated else None,
            "tier_consistency_px": stored.model.quality.tier_consistency_px if calibrated else None,
            "distortion": list(stored.model.distortion) if calibrated else None,
            "point_count": stored.model.quality.point_count if calibrated else None,
            "calibrated_at": stored.calibrated_at if calibrated else None,
            "fingerprint": stored.fingerprint if calibrated else None,
            "plane_archives": stored.plane_archives.to_dict() if calibrated else None,
        }
        # 兼容前端分区布局：两区共享同一模型状态
        return {"model": payload, "zones": {key: dict(payload) for key in ZONE_KEYS if key in CALIB_ZONE_KEYS}}

    @router.delete("/calibration/homography/model")
    async def homography_delete_model():
        removed = await asyncio.to_thread(camera_model_store.discard)
        if removed:
            gui.logger.log("calibration", "camera_model_delete", "全局相机模型已删除（视觉解算整体失效）")
        return {"ok": True, "removed": removed}

    @router.get("/calibration/homography/session")
    async def homography_session_view():
        return sweep_service.session_view()

    @router.post("/calibration/homography/start")
    async def homography_start(req: HomographyStartRequest):
        gate = getattr(gui, "robot_operation_gate", None)
        already_owned = gate is not None and gate.owner == "homography"
        try:
            if gate is not None:
                gate.acquire("homography")
            return await sweep_service.start(
                waypoint=req.waypoint,
                table_waypoint=req.table_waypoint,
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
            )
        except RobotOperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except HomographySessionError as exc:
            if gate is not None and not already_owned:
                gate.release("homography")
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/calibration/homography/shapes")
    async def homography_shapes():
        from embodied_agent.calibration.grid_shapes import shapes_info

        return {"shapes": shapes_info()}

    @router.post("/calibration/homography/anchor")
    async def homography_anchor():
        try:
            return await sweep_service.anchor()
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/sweep")
    async def homography_sweep(req: HomographySweepRequest = HomographySweepRequest()):
        try:
            return await sweep_service.sweep(req.index)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/exclude")
    async def homography_exclude(req: HomographyExcludeRequest):
        try:
            return sweep_service.exclude(req.index)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/finish")
    async def homography_finish():
        try:
            result = await sweep_service.finish()
            return result
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/table")
    async def homography_table():
        try:
            result = await sweep_service.table()
            _release_gate()
            return result
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/cancel")
    async def homography_cancel():
        result = await sweep_service.cancel()
        _release_gate()
        return result

    return router
