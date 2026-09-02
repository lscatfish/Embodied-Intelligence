# SPDX-License-Identifier: Apache-2.0
"""固定偏移校核 REST adapter。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS


class CalibDetectRequest(BaseModel):
    color: str
    waypoint: str | None = None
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
                waypoint = SOURCE_AREA_OBS
            elif req.zone == "target":
                waypoint = TARGET_AREA_OBS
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
                if waypoint == TARGET_AREA_OBS:
                    batch = await ctx.vision.detect_trays_with_evidence(req.color, pose, waypoint=waypoint)
                else:
                    batch = await ctx.vision.detect_blocks_with_evidence(req.color, pose, waypoint=waypoint)
                objects = []
                # strict zip 是对齐不变量断言（编程错误硬抛，issue #709 核定），不是
                # 业务校验：backend._detect_from_image 在同一循环内同步构建 objects
                # 与 kept_detections（估高越界的检测两侧同步剔除），该不变量
                # 「batch.detections[i] 恒为 batch.objects[i] 的同源检测」由生产侧
                # 保障且回归锁在 test_opencv_tracer（#673）——长度不齐只可能来自
                # 生产者 bug，应当炸而非降级。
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
            if waypoint == TARGET_AREA_OBS:
                objects = await ctx.vision.detect_trays(req.color, pose, waypoint=waypoint)
            else:
                objects = await ctx.vision.detect_blocks(req.color, pose, waypoint=waypoint)
        except CalibrationNotReadyError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "reason": exc.reason,
                    "message": str(exc),
                },
            ) from exc
        return {
            "objects": [
                {"x": obj.x, "y": obj.y, "angle": obj.angle, "base": ctx.vision.base_position(obj)} for obj in objects
            ]
        }

    return router
