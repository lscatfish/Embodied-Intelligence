"""固定偏移校核 REST adapter。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer


class CalibDetectRequest(BaseModel):
    color: str
    waypoint: str | None = None
    layer: str | None = None
    purpose: str | None = None
    zone: str | None = None


def create_calibration_router(gui: GuiServer, calibration) -> APIRouter:
    """创建标定识别路由；旧四自由度固定偏移接口已退役。"""
    router = APIRouter()

    def _require_agent() -> None:
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")

    @router.post("/calibration/detect")
    async def calib_detect(req: CalibDetectRequest):
        from embodied_agent.robot.client import RobotCommandError
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        _require_agent()
        waypoint = req.waypoint
        if waypoint is None:
            if req.zone == "source":
                waypoint = "source_area_obs"
            elif req.zone == "target":
                waypoint = "target_area_obs"
        if waypoint is None:
            raise HTTPException(status_code=400, detail="waypoint 必填（或兼容入参 zone: source|target）")

        ctx = gui.get_context()
        try:
            pose = await ctx.robot.get_pose()
        except (ConnectionError, RobotCommandError) as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "reason": "robot_unavailable",
                    "message": f"机械臂未连接，世界坐标与世界角度不可用: {exc}",
                },
            ) from exc
        try:
            if ctx.config.vision_backend == "opencv":
                if waypoint == "target_area_obs":
                    batch = await ctx.vision.detect_trays_with_evidence(
                        req.color,
                        pose,
                        waypoint=waypoint,
                        layer=req.layer,
                        purpose=req.purpose,
                    )
                else:
                    batch = await ctx.vision.detect_blocks_with_evidence(
                        req.color,
                        pose,
                        waypoint=waypoint,
                        layer=req.layer,
                    )
                objects = []
                for obj, detection in zip(batch.objects, batch.detections, strict=True):
                    objects.append(
                        {
                            "x": obj.x,
                            "y": obj.y,
                            "angle": obj.angle,
                            "base": ctx.vision.base_position(obj),
                            "pixel": {"x": detection["center_u"], "y": detection["center_v"]},
                            "corners_px": detection["corners_px"],
                            "world_mm": {"x": obj.x * 1000.0, "y": obj.y * 1000.0},
                            "world_angle": obj.angle,
                        }
                    )
                return {"objects": objects, "image_filename": Path(batch.image_path).name}
            if waypoint == "target_area_obs":
                objects = await ctx.vision.detect_trays(
                    req.color,
                    pose,
                    waypoint=waypoint,
                    layer=req.layer,
                    purpose=req.purpose,
                )
            else:
                objects = await ctx.vision.detect_blocks(req.color, pose, waypoint=waypoint, layer=req.layer)
        except CalibrationNotReadyError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "reason": exc.reason,
                    "waypoint": exc.waypoint,
                    "layer": exc.layer,
                    "purpose": exc.purpose,
                    "message": str(exc),
                },
            ) from exc
        return {
            "objects": [
                {"x": obj.x, "y": obj.y, "angle": obj.angle, "base": ctx.vision.base_position(obj)} for obj in objects
            ]
        }

    return router
