"""全局相机模型标定 REST adapter（issue #590；#649 拆两段：相机模型 + 平面标定）。

相机模型会话（模块 1）为序列引擎形态（issue #672 期 3）：start 建会话后经通用
步骤端点驱动——``step/{step_id}/prepare|confirm|skip``（anchor 锚定 / tip 杯尖双触
（可跳过）/ sweep 多档扫点（confirm 逐点）/ review 复核发布（confirm 带 index 为
单点重扫、缺省即 finish 求解发布，平面存档缺省）；旁路端点 start / cancel /
shapes / jog / jog_steps / exclude 保留独立（#672 裁决 4）。
平面标定会话（模块 2，同文件同族，**#672 期 3 PR-B 序列引擎形态**）：前置=模块 1
已发布；``slot`` 盘面步 → ``table`` 台面步（confirm 载荷 ``{"action": "touch"|
"capture"|"grid_sweep"}`` 承载子动作、缺省为阶段完成确认——table 步完成即写平面
存档 + 热更新）；旁路端点 start / cancel / status / jog / jog_steps 保留独立
（#672 裁决 3/4）。
会话服务经 ``create_calibration_session_services`` 组合根创建共享单例（issue #667
期 4b）：本域路由与统一运动控制端点（``api/motion_control.py`` 会话模块 jog
dispatch）同源注入；两会话的 jog 前端已切统一端点 ``POST /api/motion/jog``，
本文件旁路 jog/jog_steps 端点与统一路径共用同一服务方法（无重复实现），前端切走
后保留至 4c 删除（届时全仓扫残留）。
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


class PlaneJogRequest(BaseModel):
    axis: str  # x / y / z（仅平移，旋转不提供）
    direction: int = 1
    translation_step_mm: float = 1.0


def create_calibration_session_services(
    gui: GuiServer,
    config: AppConfig,
    *,
    camera_model_store: CameraModelStore,
    robot,
    detection,
    motion=None,
    verticality=None,
) -> tuple[HomographySweepService, PlaneCalibrationService]:
    """创建 homography/plane 两个标定会话服务（组合根共享单例，issue #667 期 4b）。

    服务由 api/router.py 组合根创建一次，同源注入本域路由与会话 jog 通道
    （统一端点 POST /api/motion/jog dispatch 到同两个服务对象——同一功能一处实现，
    旧旁路端点 /calibration/{homography,plane}/jog 与统一路径共用服务方法，
    前端切走后端点保留至 4c 删除）。verticality（垂直度会话服务）提供 ΔR 读取器——
    杯尖双触就位姿态须与生产抓取同族（issue #658）。
    """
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
    return sweep_service, plane_service


def create_homography_router(
    gui: GuiServer,
    config: AppConfig,
    *,
    camera_model_store: CameraModelStore,
    sweep_service: HomographySweepService,
    plane_service: PlaneCalibrationService,
) -> APIRouter:
    """创建全局相机模型标定会话路由（模块 1 + 平面标定会话模块 2）。

    会话服务经组合根注入（`create_calibration_session_services` 创建，
    issue #667 期 4b 后与统一运动控制端点共享同两个实例）；camera_model_store
    一律注入（issue #401 实例归一）：路由层不自建 store、不挂变更回调；「写入即通知」
    的订阅（vision 热更新/校正刷新/补偿刷新）全部在 cli 组合根注册。
    """
    router = APIRouter()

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
        """会话全量状态 + 序列聚合（``{sequence: [{id, label, state}], current, view}``，#672 期 3）。"""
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

    @router.post("/calibration/homography/step/{step_id}/prepare")
    async def homography_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；如 tip 双触 {"side": "pos"|"neg"}。"""
        try:
            return await sweep_service.prepare_step(step_id, payload)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/step/{step_id}/confirm")
    async def homography_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；载荷按步骤语义：

        - anchor：无载荷（锚定确认）；
        - tip：{"side": "pos"|"neg"}（记录一侧触摸，双触齐自动推进）；
        - sweep：{"index": n} 可缺省——缺省按游标扫下一点、带 index 重扫该点；
        - review：{"index": n} 为单点重扫、缺省即 finish 求解发布。
        """
        try:
            result = await sweep_service.confirm_step(step_id, payload)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if result.get("done") and not sweep_service.session_view().get("active"):
            _release_gate("homography")  # 序列完成（finish 发布）→ 释放 gate
        return result

    @router.post("/calibration/homography/step/{step_id}/skip")
    async def homography_step_skip(step_id: str):
        """跳过当前可选步骤（必需步骤 400 拒绝）；如 tip 双触跳过直接进扫点。"""
        try:
            return await sweep_service.skip_step(step_id)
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

    @router.post("/calibration/homography/cancel")
    async def homography_cancel():
        result = await sweep_service.cancel()
        _release_gate("homography")
        return result

    # ─── 平面标定会话（模块 2，issue #649；#672 期 3 PR-B 序列引擎形态）───

    @router.get("/calibration/plane/status")
    async def plane_status():
        """平面标定会话状态（active/phase/每槽计数/警告/结果 + 序列聚合）。"""
        return plane_service.session_view()

    @router.get("/calibration/plane/session")
    async def plane_session_view():
        """会话全量状态 + 序列聚合（``{sequence: [{id, label, state}], current, view}``，#672 期 3）。"""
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

    @router.post("/calibration/plane/step/{step_id}/prepare")
    async def plane_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；plane 两步均为人工点动就位，缺省无操作。"""
        try:
            return await plane_service.prepare_step(step_id, payload)
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/step/{step_id}/confirm")
    async def plane_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；载荷按步骤语义：

        - slot / table（多点步）：``{"action": "touch"}`` 记录一次触摸（存档唯一来源）、
          ``{"action": "capture"}`` 原地拍一帧、``{"action": "grid_sweep", "index": n?}``
          自动网格扫一个点（index 缺省按游标推进）——均为可选交叉校验；
        - 缺省（无 action）：阶段完成确认——slot 步即原 confirm_slots（盘面 = 触摸
          中位，进入台面步）、table 步即原 confirm_table（台面 = 块顶中位 − 块高，
          写平面存档 + 热更新）。
        """
        try:
            result = await plane_service.confirm_step(step_id, payload)
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if result.get("done") and not plane_service.session_view().get("active"):
            _release_gate("plane")  # 序列完成（台面发布）→ 释放 gate
        return result

    @router.post("/calibration/plane/step/{step_id}/skip")
    async def plane_step_skip(step_id: str):
        """跳过当前可选步骤（plane 两步均为必需，400 拒绝）。"""
        try:
            return await plane_service.skip_step(step_id)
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

    @router.post("/calibration/plane/cancel")
    async def plane_cancel():
        result = await plane_service.cancel()
        _release_gate("plane")
        return result

    return router
