"""统一运动控制 REST adapter（/api/motion/*，issue #667 期 4a）。

与运动配置路由（api/motion.py）同前缀共存：本文件只管模块激活互斥与统一点动，
不含配置读写。端点：

- GET  /motion/active：当前激活模块 ID（面板轮询，渲染三态）；
- POST /motion/activate {module, force?}：激活（幂等；冲突 409 + active；
  force=True 强制接管，写审计日志）；
- POST /motion/deactivate {module}：释放（仅持有者生效）；
- POST /motion/jog {module, axis, direction, translation_step_mm?, rotation_step_deg?}：
  统一 6DOF 点动入口闸——hub.require(module) 后按模块路由到对应 flow。
  4a 期仅接入 debug（ManualMotion）；homography/plane（4b）、placement/
  verticality/compensation（4c）迁入后，旧会话 jog 端点删除。

409 报文统一 `detail={"active": str | null, "message": str}`（active 字段供前端
渲染"被谁占用"，message 为可读文案）。
"""

from __future__ import annotations

import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.motion_hub import (
    MOTION_JOG_READY_MODULES,
    MOTION_MODULE_IDS,
    MotionBusyError,
)

_TRANS_AXES = ("x", "y", "z")
_ROT_AXES = ("roll", "pitch", "yaw")
_ARM_COMM_ERRORS = (ConnectionError, RobotCommandError)


class MotionModuleRequest(BaseModel):
    module: str
    force: bool = False  # 强制接管（仅 debug 面板语义开放，前端限制 + 服务端审计日志）


class MotionJogRequest(BaseModel):
    module: str
    axis: str  # x/y/z/roll/pitch/yaw
    direction: int  # +1 / -1
    translation_step_mm: float = 10.0  # 平移轴步长
    rotation_step_deg: float = 5.0  # 旋转轴步长


def _busy_detail(exc: MotionBusyError) -> dict:
    return {"active": exc.active_id, "message": str(exc)}


def create_motion_control_router(gui: GuiServer, motion: MotionManager | None = None) -> APIRouter:
    """创建统一运动控制路由。

    motion：共享 MotionManager（组合根注入）；未注入时 activate/deactivate 等
    互斥端点仍可用，jog 返回 503（测试/独立运行形态）。
    """

    router = APIRouter()

    @router.get("/motion/active")
    async def motion_active():
        """当前激活模块 ID（面板轮询；null = 空闲）。"""
        return {"active": gui.motion_hub.active}

    @router.post("/motion/activate")
    async def motion_activate(req: MotionModuleRequest):
        hub = gui.motion_hub
        try:
            previous = hub.active
            hub.activate(req.module, force=req.force)
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=_busy_detail(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if req.force and previous is not None and previous != req.module:
            gui.logger.log("motion_hub", "force_takeover", f"模块 {req.module} 强制接管运动控制（原持有者 {previous}）")
        return {"ok": True, "active": hub.active}

    @router.post("/motion/deactivate")
    async def motion_deactivate(req: MotionModuleRequest):
        hub = gui.motion_hub
        try:
            hub.deactivate(req.module)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "active": hub.active}

    @router.post("/motion/jog")
    async def motion_jog(req: MotionJogRequest):
        hub = gui.motion_hub
        try:
            hub.require(req.module)
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=_busy_detail(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if req.module not in MOTION_JOG_READY_MODULES:
            raise HTTPException(
                status_code=400,
                detail=f"模块 {req.module} 尚未接入统一点动（已接入: {', '.join(MOTION_JOG_READY_MODULES)}；其余 4b/4c 期迁移）",
            )
        if motion is None:
            raise HTTPException(status_code=503, detail="MotionManager 未注入")
        if req.direction not in (1, -1):
            raise HTTPException(status_code=400, detail="direction 必须为 +1 或 -1")
        # debug 分支：与 /api/debug/arm/jog 同一执行路径（ManualMotion 单步点动）。
        # 4b/4c 各会话迁入后在此按模块路由到其持有的 flow，旧端点随即删除。
        manual = await motion.manual()
        try:
            if req.axis in _TRANS_AXES:
                step_m = req.direction * req.translation_step_mm / 1000.0
                deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
                deltas[req.axis] = step_m
                await manual.move_relative(deltas["x"], deltas["y"], deltas["z"])
                return {"ok": True, "module": req.module, "moved": deltas}
            if req.axis in _ROT_AXES:
                step_rad = req.direction * math.radians(req.rotation_step_deg)
                deltas = {"roll": 0.0, "pitch": 0.0, "yaw": 0.0}
                deltas[req.axis] = step_rad
                await manual.rotate_relative(deltas["roll"], deltas["pitch"], deltas["yaw"])
                return {"ok": True, "module": req.module, "rotated": deltas}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
        raise HTTPException(status_code=400, detail=f"非法 axis: {req.axis}（应为 x/y/z/roll/pitch/yaw）")

    return router


__all__ = [
    "MOTION_MODULE_IDS",
    "MotionJogRequest",
    "MotionModuleRequest",
    "create_motion_control_router",
]
