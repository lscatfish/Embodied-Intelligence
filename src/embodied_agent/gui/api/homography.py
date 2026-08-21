"""全局相机模型标定 REST adapter（issue #590；#649 拆两段：相机模型 + 平面标定）。

相机模型会话流程（模块 1）：start（锚定预备）→ anchor → sweep（多档 × 网格，逐点）
→ review（exclude/重扫）→ finish（求解 + 质量闸 + 直接发布相机模型，平面存档缺省）。
平面标定会话（模块 2，同文件同族）：前置=模块 1 已发布；阶段 A（槽底，多拍聚合）
→ confirm_slots → 阶段 B（台面，块顶多拍聚合）→ confirm_table（写平面存档 + 热更新）。
层管理端点随用途层体系一并退役——全场只有一个模型文件，status 展示其质量与存档状态。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService
from embodied_agent.calibration.plane_session import (
    DEFAULT_GRID_STEP_MM,
    JOG_TRANSLATION_STEPS_MM,
    PlaneCalibrationError,
    PlaneCalibrationService,
)
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.zones import CALIB_ZONE_KEYS, ZONE_KEYS
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.operation_gate import RobotOperationBusyError
from embodied_agent.robot.waypoint import TARGET_AREA_OBS


class HomographyStartRequest(BaseModel):
    waypoint: str = TARGET_AREA_OBS
    color: str = "RED"
    grid_step_mm: float = 40.0
    shape: str = "grid3x3"  # 具名形状或参数化 grid{cols}x{rows}（issue #670 期 2）
    grid_step_y_mm: float | None = None  # Y 向步长（可变长宽比）；None = 与 X 同
    force: bool = False


class HomographySweepRequest(BaseModel):
    index: int | None = None


class HomographyTipTouchRequest(BaseModel):
    side: str  # "pos"（+45°）/ "neg"（−45°）


class HomographyExcludeRequest(BaseModel):
    index: int


class HomographyJogRequest(BaseModel):
    axis: str  # x / y / z（会话内点动仅平移，旋转不提供）
    direction: int = 1
    translation_step_mm: float = 1.0


class PlaneStartRequest(BaseModel):
    color: str = "RED"
    grid_step_mm: float = DEFAULT_GRID_STEP_MM
    shape: str = "grid3x3"
    force: bool = False


class PlaneGridSweepRequest(BaseModel):
    index: int | None = None


class PlaneJogRequest(BaseModel):
    axis: str  # x / y / z（仅平移，旋转不提供）
    direction: int = 1
    translation_step_mm: float = 1.0


def create_homography_router(
    gui: GuiServer,
    config: AppConfig,
    *,
    camera_model_store: CameraModelStore,
    robot,
    detection,
    motion=None,
    verticality=None,
) -> APIRouter:
    """创建全局相机模型标定会话路由（模块 1 + 平面标定会话模块 2）。

    camera_model_store 一律注入（issue #401 实例归一）：路由层不自建 store、
    不挂变更回调；「写入即通知」的订阅（vision 热更新/校正刷新/补偿刷新）
    全部在 cli 组合根注册。verticality（垂直度会话服务）提供 ΔR 读取器——
    杯尖双触就位姿态须与生产抓取同族（issue #658）。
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
        verticality_correction_provider=(verticality.current_correction if verticality is not None else None),
    )
    plane_service = PlaneCalibrationService(
        robot=robot,
        waypoints=gui.waypoints,
        get_context=gui.get_context,
        detection=detection,
        config=config,
        motion=motion,
        logger=gui.logger,
        camera_model_store=camera_model_store,
    )

    def _release_gate(owner: str) -> None:
        gate = getattr(gui, "robot_operation_gate", None)
        if gate is not None:
            gate.release(owner)

    @router.get("/calibration/homography/status")
    async def homography_status():
        """全局模型状态：是否已标定、质量指标与平面存档（分区视角：标定全场共享）。

        distortion_active（issue #670 期 1）= config.camera_distortion_apply 且存档
        畸变非全零；distortion 字段保留存档原值。
        """
        stored = await asyncio.to_thread(camera_model_store.load)
        calibrated = stored is not None
        plane_calibrated = calibrated and stored.plane_archives is not None
        distortion_apply = bool(getattr(config, "camera_distortion_apply", True))
        stored_distortion = stored.model.distortion if calibrated else None
        distortion_active = calibrated and distortion_apply and any(value != 0.0 for value in stored_distortion)
        payload = {
            "calibrated": calibrated,
            "plane_calibrated": plane_calibrated,
            "reprojection_error_px": stored.model.quality.reprojection_error_px if calibrated else None,
            "tier_consistency_px": stored.model.quality.tier_consistency_px if calibrated else None,
            "distortion": list(stored.model.distortion) if calibrated else None,
            "distortion_active": distortion_active,
            "point_count": stored.model.quality.point_count if calibrated else None,
            "calibrated_at": stored.calibrated_at if calibrated else None,
            "fingerprint": stored.fingerprint if calibrated else None,
            "plane_archives": stored.plane_archives.to_dict() if plane_calibrated else None,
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
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
                grid_step_y_mm=req.grid_step_y_mm,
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

    @router.post("/calibration/homography/tip_prepare")
    async def homography_tip_prepare(req: HomographyTipTouchRequest):
        """杯尖双触就位（issue #658）：臂移到 anchor 点上方、rz 偏 ±45° 的 ΔR 校正姿态。"""
        try:
            return await sweep_service.tip_prepare(req.side)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/tip_confirm")
    async def homography_tip_confirm(req: HomographyTipTouchRequest):
        """记录一侧触摸；两侧齐了即解算杯尖偏心（守卫拒收报错并清空重触）。"""
        try:
            return await sweep_service.tip_confirm(req.side)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/tip_skip")
    async def homography_tip_skip():
        """完成或跳过双触，进入扫点相位。"""
        try:
            return await sweep_service.tip_skip()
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

    @router.post("/calibration/homography/jog")
    async def homography_jog(req: HomographyJogRequest):
        """会话内平移点动（issue #668）：anchor/tip 相位放行，z 向下降即满足触摸就位。
        会话内运动不经 gate（gate 豁免，照 plane_jog 抄）。"""
        try:
            return await sweep_service.jog(
                axis=req.axis,
                direction=req.direction,
                translation_step_mm=req.translation_step_mm,
            )
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/calibration/homography/jog_steps")
    async def homography_jog_steps():
        """会话内平移点动步长表（复用 JOG_TRANSLATION_STEPS_MM，前端下拉用）。"""
        return {"translation_steps_mm": list(JOG_TRANSLATION_STEPS_MM)}

    @router.post("/calibration/homography/finish")
    async def homography_finish():
        try:
            result = await sweep_service.finish()
            _release_gate("homography")
            return result
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/cancel")
    async def homography_cancel():
        result = await sweep_service.cancel()
        _release_gate("homography")
        return result

    # ─── 平面标定会话（模块 2，issue #649）───

    @router.get("/calibration/plane/status")
    async def plane_status():
        """平面标定会话状态（active/phase/每槽计数/警告/结果）。"""
        return plane_service.session_view()

    @router.post("/calibration/plane/start")
    async def plane_start(req: PlaneStartRequest):
        gate = getattr(gui, "robot_operation_gate", None)
        already_owned = gate is not None and gate.owner == "plane"
        try:
            if gate is not None:
                gate.acquire("plane")
            return await plane_service.start(
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
            )
        except RobotOperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PlaneCalibrationError as exc:
            if gate is not None and not already_owned:
                gate.release("plane")
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/capture")
    async def plane_capture():
        try:
            return await plane_service.capture()
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/touch")
    async def plane_touch():
        """记录一次触摸（issue #660/#661 全触摸链）：阶段 A 盘面任意空位 / 阶段 B 标定块顶面，
        GETPOSE z 入账——高度只信触摸，面积估高仅作交叉校验。"""
        try:
            return await plane_service.touch()
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/grid_sweep")
    async def plane_grid_sweep(req: PlaneGridSweepRequest = PlaneGridSweepRequest()):
        try:
            return await plane_service.grid_sweep(req.index)
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/jog")
    async def plane_jog(req: PlaneJogRequest):
        try:
            return await plane_service.jog(
                axis=req.axis,
                direction=req.direction,
                translation_step_mm=req.translation_step_mm,
            )
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/calibration/plane/jog_steps")
    async def plane_jog_steps():
        """平移点动步长表（复用垂直度尖点平移步长，前端下拉用）。"""
        return {"translation_steps_mm": list(JOG_TRANSLATION_STEPS_MM)}

    @router.post("/calibration/plane/confirm_slots")
    async def plane_confirm_slots():
        try:
            return await plane_service.confirm_slots()
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/confirm_table")
    async def plane_confirm_table():
        try:
            result = await plane_service.confirm_table()
            _release_gate("plane")
            return result
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/cancel")
    async def plane_cancel():
        result = await plane_service.cancel()
        _release_gate("plane")
        return result

    return router
