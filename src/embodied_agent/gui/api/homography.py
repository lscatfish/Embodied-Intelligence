"""Homography 标定 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.homography_catalog import (
    CALIB_DIR,
    PURPOSE_LABELS,
    PURPOSE_WAYPOINTS,
    PURPOSES,
    CatalogChange,
    ChangeKind,
    HomographyCatalog,
    InvalidLayerScopeError,
    LayerNotFoundError,
    LayerRef,
    LayerScope,
)
from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.zones import CALIB_ZONE_KEYS, STANDARD_TARGET_DESCS, ZONE_KEYS
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.operation_gate import RobotOperationBusyError


class HomographyStartRequest(BaseModel):
    waypoint: str
    layer_name: str = "default"
    color: str = "RED"
    grid_step_mm: float = 40.0
    shape: str = "grid3x3"
    purpose: str | None = None
    force: bool = False


class HomographyDefaultLayerRequest(BaseModel):
    waypoint: str
    layer: str
    purpose: str | None = None
    force: bool = False


class HomographySweepRequest(BaseModel):
    index: int | None = None


class HomographyExcludeRequest(BaseModel):
    index: int


class HomographyFinishRequest(BaseModel):
    anchor_z: float | None = None


def create_homography_router(
    gui: GuiServer,
    config: AppConfig,
    *,
    homography_dir: str | None,
    robot,
    detection,
    motion=None,
    placement_correction=None,
    tool_tip_reader=None,
) -> APIRouter:
    """创建 Homography 目录管理与扫点会话路由。"""
    router = APIRouter()

    def _reload_vision_calibration(waypoint: str) -> None:
        ctx = gui.get_context()
        if ctx is not None:
            ctx.vision.reload_calibration(waypoint)

    def _apply_catalog_change(change: CatalogChange) -> None:
        ctx = gui.get_context()
        if ctx is not None:
            if change.kind is ChangeKind.REMOVE:
                ctx.vision.remove_calibration(change.waypoint)
            else:
                _reload_vision_calibration(change.waypoint)
        if placement_correction is not None:
            placement_correction.refresh_current_correction()

    catalog = HomographyCatalog(homography_dir or str(CALIB_DIR), on_change=_apply_catalog_change)
    sweep_service = HomographySweepService(
        robot=robot,
        waypoints=gui.waypoints,
        get_context=gui.get_context,
        detection=detection,
        config=config,
        motion=motion,
        logger=gui.logger,
        catalog=catalog,
        tool_tip_reader=tool_tip_reader,
    )

    @router.get("/calibration/homography/status")
    async def homography_status():
        def _scope_status(scope) -> dict:
            default_model = scope.default
            warning_models = [layer for layer in scope.layers if layer.error_excessive]
            return {
                "calibrated": default_model is not None,
                "default_layer": default_model.ref.name if default_model else None,
                "layer_count": len(scope.layers),
                "reprojection_error_px": (
                    default_model.reprojection_error
                    if default_model
                    else max((layer.reprojection_error for layer in warning_models), default=None)
                ),
                "error_excessive": bool(warning_models),
            }

        def _build_status() -> dict:
            status = {}
            for key in ZONE_KEYS:
                view = catalog.inspect(key)
                if key in PURPOSE_WAYPOINTS:
                    purposes = {scope.scope.purpose: _scope_status(scope) for scope in view.scopes}
                    status[key] = {
                        "calibrated": all(item["calibrated"] for item in purposes.values()),
                        "purposes": purposes,
                    }
                else:
                    status[key] = _scope_status(view.scope())
            return status

        return await asyncio.to_thread(_build_status)

    @router.get("/calibration/homography/layers")
    async def homography_layers(waypoint: str):
        def _group(scope) -> dict:
            default = scope.default.ref.name if scope.default else None
            return {
                "purpose": scope.scope.purpose,
                "purpose_label": scope.purpose_label,
                "default_layer": default,
                "layers": [
                    {
                        "layer": layer.ref.name,
                        "anchor_z": layer.anchor_z,
                        "reprojection_error_px": layer.reprojection_error,
                        "error_excessive": layer.error_excessive,
                        "point_count": layer.point_count,
                        "calibrated_at": layer.calibrated_at,
                        "revision_id": layer.revision_id,
                        "fingerprint": layer.fingerprint,
                        "is_default": layer.ref.name == default,
                    }
                    for layer in scope.layers
                ],
            }

        view = await asyncio.to_thread(catalog.inspect, waypoint)
        return {"waypoint": waypoint, "groups": [_group(scope) for scope in view.scopes]}

    @router.get("/calibration/homography/targets")
    async def homography_targets():
        all_waypoints = gui.waypoints.list_all()

        def _label(key: str) -> str:
            return (all_waypoints.get(key) or {}).get("note") or key

        targets = []
        for key in ZONE_KEYS:
            if key in CALIB_ZONE_KEYS and key not in PURPOSE_WAYPOINTS:
                description = STANDARD_TARGET_DESCS.get(key)
                label = _label(key) + (f"（{description}）" if description else "")
                targets.append({"key": key, "waypoint": key, "purpose": None, "label": label})
        for key in ZONE_KEYS:
            if key in PURPOSE_WAYPOINTS:
                for purpose in PURPOSES:
                    targets.append(
                        {
                            "key": f"{key}:{purpose}",
                            "waypoint": key,
                            "purpose": purpose,
                            "label": f"{_label(key)}·{PURPOSE_LABELS[purpose]}",
                        }
                    )
        return {"targets": targets}

    @router.post("/calibration/homography/layers/default")
    async def homography_set_default(req: HomographyDefaultLayerRequest):
        try:
            await asyncio.to_thread(
                catalog.choose_default,
                LayerRef(LayerScope(req.waypoint, req.purpose), req.layer),
                force=req.force,
            )
        except (InvalidLayerScopeError, LayerNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        scope = f"{req.waypoint}/{req.purpose}" if req.purpose else req.waypoint
        gui.logger.log("calibration", "homography_default", f"默认层切换: {scope} → {req.layer}")
        return {"ok": True}

    @router.delete("/calibration/homography/layers/{waypoint}/{layer}")
    async def homography_delete_layer(waypoint: str, layer: str, purpose: str | None = None):
        try:
            removed = await asyncio.to_thread(catalog.discard_layer, LayerRef(LayerScope(waypoint, purpose), layer))
        except InvalidLayerScopeError:
            removed = False
        if not removed:
            scope = f"{waypoint}/{purpose}" if purpose else waypoint
            raise HTTPException(status_code=404, detail=f"标定层不存在: {scope}/{layer}")
        scope = f"{waypoint}/{purpose}" if purpose else waypoint
        gui.logger.log("calibration", "homography_delete", f"已删除标定层: {scope}/{layer}")
        return {"ok": True}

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
                layer_name=req.layer_name,
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
                purpose=req.purpose,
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
    async def homography_finish(req: HomographyFinishRequest = HomographyFinishRequest()):
        try:
            result = await sweep_service.finish(req.anchor_z)
            gate = getattr(gui, "robot_operation_gate", None)
            if gate is not None:
                gate.release("homography")
            return result
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/cancel")
    async def homography_cancel():
        result = await sweep_service.cancel()
        gate = getattr(gui, "robot_operation_gate", None)
        if gate is not None:
            gate.release("homography")
        return result

    @router.delete("/calibration/homography/{waypoint}")
    async def homography_delete(waypoint: str):
        await asyncio.to_thread(catalog.discard_waypoint, waypoint)
        gui.logger.log("calibration", "homography_delete", f"已删除观察位全部标定: {waypoint}")
        return {"ok": True}

    return router
