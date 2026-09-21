# SPDX-License-Identifier: Apache-2.0
"""全局相机模型标定 REST adapter（issue #590；#649 拆两段：相机模型 + 平面标定）。

相机模型会话（模块 1）为序列引擎形态（issue #672 期 3）：start 建会话即前置记录
anchor（issue #734——点开始 GETPOSE 落标定块基准，不移动机器人，z 校验不通过拒绝），
后经通用步骤端点驱动——``step/{step_id}/prepare|confirm|skip``（tip 杯尖双触
（可跳过，prepare 自动下降到 anchor 接触高度）/ locate 归中定位（confirm 逐子阶段，
issue #734）/ sweep 多档扫点（confirm 逐点）/ review 复核发布（confirm 带 index 为
单点重扫、缺省即 finish 求解发布，平面存档缺省）；旁路端点 start / cancel /
shapes / exclude 保留独立（#672 裁决 4）。
平面标定会话（模块 2，同文件同族，**#672 期 3 PR-B 序列引擎形态**）：前置=模块 1
已发布；``slot`` 盘面步 → ``table`` 台面步（confirm 载荷 ``{"action": "touch"|
"capture"|"grid_sweep"}`` 承载子动作、缺省为阶段完成确认——table 步完成即写平面
存档 + 热更新）；旁路端点 start / cancel 保留独立（#672 裁决 3/4）。旧
``GET /calibration/plane/status`` 与 ``/session`` 返回同一会话视图且前端零消费，
已按旁路去重删除（issue #704）；homography 的 ``GET /status`` 返回全局模型状态
（与 /session 会话视图分工），保留。
会话服务经 ``create_calibration_session_services`` 组合根创建共享单例（issue #667
期 4b）：本域路由与统一运动控制端点（``api/motion_control.py`` 会话模块 jog
dispatch）同源注入；会话点动走统一端点 ``POST /api/motion/jog``，本文件旧旁路
jog/jog_steps 端点已随前端全量切走删除（issue #667 期 4c 少兼容收官）。
层管理端点随用途层体系一并退役——全场只有一个模型文件，status 展示其质量与存档状态。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.homography.sweep import HomographySweepService
from embodied_agent.calibration.plane.session import (
    DEFAULT_GRID_STEP_MM,
    PlaneCalibrationError,
    PlaneCalibrationService,
)
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.step_payload import validate_step_payload
from embodied_agent.gui.api.zones import CALIB_ZONE_KEYS, ZONE_KEYS
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.motion_hub import MotionBusyError
from robot_protocol.waypoint_names import TARGET_AREA_OBS


class HomographyStartRequest(BaseModel):
    waypoint: str = TARGET_AREA_OBS
    color: str = "RED"
    grid_step_mm: float | None = None  # X 向步长（mm）；None = 自动（locate 反算铺满视野，issue #734）
    shape: str = "grid3x3"  # 具名形状或参数化 grid{cols}x{rows}（issue #670 期 2）
    grid_step_y_mm: float | None = None  # Y 向步长（可变长宽比）；None = 自动/与 X 同
    force: bool = False


class HomographyExcludeRequest(BaseModel):
    index: int


class PlaneStartRequest(BaseModel):
    color: str = "RED"
    grid_step_mm: float = DEFAULT_GRID_STEP_MM
    shape: str = "grid3x3"
    force: bool = False


def create_calibration_session_services(
    gui: GuiServer,
    config: AppConfig,
    *,
    camera_model_store: CameraModelStore,
    robot,
    detection,
    motion=None,
) -> tuple[HomographySweepService, PlaneCalibrationService]:
    """创建 homography/plane 两个标定会话服务（组合根共享单例，issue #667 期 4b）。

    服务由 api/router.py 组合根创建一次，同源注入本域路由与会话 jog 通道
    （统一端点 POST /api/motion/jog dispatch 到同两个服务对象——同一功能一处实现；
    旧旁路 jog 端点已删，issue #667 期 4c）。杯尖双触的 ΔR 读取器接线随 tip 步
    一并迁往工具标定会话（issue #735，calibration/tool/，组合根 cli.py 装配）。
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

    def _deactivate_module(module_id: str) -> None:
        gui.motion_hub.deactivate(module_id)

    @router.get("/calibration/homography/status")
    async def homography_status():
        """全局模型状态：是否已标定、质量指标与平面存档（分区视角：标定全场共享）。

        distortion_active（issue #670 期 1）= config.camera_distortion_apply 且存档
        畸变非全零；distortion 字段保留存档原值。intrinsics_estimate（issue #1811）
        为存档的有效焦距估计诊断；旧存档无诊断字段时展示 not_estimated（历史
        事实的正式表达——该模型发布时焦距估计机制尚未上线）。
        """
        stored = await asyncio.to_thread(camera_model_store.load)
        calibrated = stored is not None
        plane_calibrated = calibrated and stored.plane_archives is not None
        distortion_apply = bool(getattr(config, "camera_distortion_apply", True))
        stored_distortion = stored.model.distortion if calibrated else None
        distortion_active = calibrated and distortion_apply and any(value != 0.0 for value in stored_distortion)
        if calibrated:
            intrinsics = (
                stored.intrinsics_estimate.to_dict()
                if stored.intrinsics_estimate is not None
                else {"status": "not_estimated"}
            )
        else:
            intrinsics = None
        payload = {
            "calibrated": calibrated,
            "plane_calibrated": plane_calibrated,
            "reprojection_error_px": stored.model.quality.reprojection_error_px if calibrated else None,
            "tier_consistency_px": stored.model.quality.tier_consistency_px if calibrated else None,
            "distortion": list(stored.model.distortion) if calibrated else None,
            "distortion_active": distortion_active,
            # 世界偏移校正（issue #1863 斜角自检）：模型发布携带的锚定偏移消偏量（mm；
            # (0,0) = 未校正——旧模型/自检通过无需校正）
            "world_offset_mm": list(stored.model.world_offset_mm) if calibrated else None,
            "point_count": stored.model.quality.point_count if calibrated else None,
            "calibrated_at": stored.calibrated_at if calibrated else None,
            "fingerprint": stored.fingerprint if calibrated else None,
            "plane_archives": stored.plane_archives.to_dict() if plane_calibrated else None,
            "intrinsics_estimate": intrinsics,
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
        hub = gui.motion_hub
        already_owned = hub.active == "homography"
        try:
            hub.activate("homography")
            return await sweep_service.start(
                waypoint=req.waypoint,
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
                grid_step_y_mm=req.grid_step_y_mm,
            )
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except HomographySessionError as exc:
            if not already_owned:
                hub.deactivate("homography")
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except BaseException:
            # 会话错误之外的异常（如 start 前置 anchor GETPOSE 的机械臂通信异常）同样
            # 必须释放本次激活——否则 30s 宽限内其他模块一律 409（issue #1063）。
            # 只补释放、原样重抛，不吞异常（该抛就抛）；already_owned 幂等重激活不释放。
            if not already_owned:
                hub.deactivate("homography")
            raise

    @router.get("/calibration/homography/shapes")
    async def homography_shapes():
        from embodied_agent.calibration.homography.grid_shapes import shapes_info

        return {"shapes": shapes_info()}

    @router.post("/calibration/homography/step/{step_id}/prepare")
    async def homography_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；如 tip 双触 {"side": "pos"|"neg"}。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            return await sweep_service.prepare_step(step_id, body.model_dump(exclude_none=True))
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/step/{step_id}/confirm")
    async def homography_step_confirm(step_id: str, payload: dict | None = None):
        """确认推进（通用序列端点，issue #672 期 3）；载荷按步骤语义：

        - tip：{"side": "pos"|"neg"}（记录一侧触摸，双触齐自动推进）；
        - locate：无载荷（confirm 逐子阶段推进：粗定位/归中/复检，issue #734）；
          {"resume_at_current": true} 接管续跑——首帧照不到人工找块后从当前位姿重启粗定位（#1872）；
        - sweep：{"index": n} 可缺省——缺省按游标扫下一点、带 index 重扫该点；
        - review：{"index": n} 为单点重扫、缺省即 finish 求解发布。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            result = await sweep_service.confirm_step(step_id, body.model_dump(exclude_none=True))
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if result.get("done") and not sweep_service.session_view().get("active"):
            _deactivate_module("homography")  # 序列完成（finish 发布）→ 释放 hub 激活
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

    @router.post("/calibration/homography/cancel")
    async def homography_cancel():
        result = await sweep_service.cancel()
        _deactivate_module("homography")
        return result

    # ─── 平面标定会话（模块 2，issue #649；#672 期 3 PR-B 序列引擎形态）───

    @router.get("/calibration/plane/session")
    async def plane_session_view():
        """会话全量状态 + 序列聚合（``{sequence: [{id, label, state}], current, view}``，#672 期 3）。"""
        return plane_service.session_view()

    @router.post("/calibration/plane/start")
    async def plane_start(req: PlaneStartRequest):
        hub = gui.motion_hub
        already_owned = hub.active == "plane"
        try:
            hub.activate("plane")
            return await plane_service.start(
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
            )
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PlaneCalibrationError as exc:
            if not already_owned:
                hub.deactivate("plane")
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except BaseException:
            # 同 homography_start（issue #1063）：非会话异常原样重抛前释放本次激活
            if not already_owned:
                hub.deactivate("plane")
            raise

    @router.post("/calibration/plane/step/{step_id}/prepare")
    async def plane_step_prepare(step_id: str, payload: dict | None = None):
        """当前步骤就位（通用序列端点，issue #672 期 3）；plane 两步均为人工点动就位，缺省无操作。

        载荷类型校验见 step_payload（畸形 400，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            return await plane_service.prepare_step(step_id, body.model_dump(exclude_none=True))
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

        载荷类型校验见 step_payload（畸形 400，如 index 非 int 时不再 500，issue #704）。
        """
        body = validate_step_payload(payload)
        try:
            result = await plane_service.confirm_step(step_id, body.model_dump(exclude_none=True))
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if result.get("done") and not plane_service.session_view().get("active"):
            _deactivate_module("plane")  # 序列完成（台面发布）→ 释放 hub 激活
        return result

    @router.post("/calibration/plane/step/{step_id}/skip")
    async def plane_step_skip(step_id: str):
        """跳过当前可选步骤（plane 两步均为必需，400 拒绝）。"""
        try:
            return await plane_service.skip_step(step_id)
        except PlaneCalibrationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/plane/cancel")
    async def plane_cancel():
        result = await plane_service.cancel()
        _deactivate_module("plane")
        return result

    return router
