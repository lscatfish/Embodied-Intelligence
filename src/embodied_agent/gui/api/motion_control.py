"""统一运动控制 REST adapter（/api/motion/*，issue #667 期 4a/4b）。

与运动配置路由（api/motion.py）同前缀共存：本文件只管模块激活互斥与统一点动，
不含配置读写。端点：

- GET  /motion/active：当前激活模块 ID（面板轮询，渲染三态）；
- POST /motion/activate {module, force?}：激活（幂等；冲突 409 + active）；
  force=True 强制接管仅对 debug 模块开放（其余 403），写审计日志；
- POST /motion/deactivate {module}：释放（仅持有者生效）；
- POST /motion/jog {module, axis, direction, translation_step_mm?, rotation_step_deg?}：
  统一 6DOF 点动入口闸——hub.require(module) 后按模块路由：
  debug → `MotionManager.manual()`（axis→增量映射复用 motion 层唯一实现
  flows/manual.py::jog_step_deltas，与旧 /api/debug/arm/jog 共用，该旧端点 4c 删）；
  homography/plane（4b）→ 组合根注入的会话服务公开 `jog` 方法（期 3 的步骤级
  放行守卫——如 sweep/review 扫点期间拒绝——保留在服务内，端点只做错误翻译，
  不重实现 jog 逻辑）；placement/verticality/compensation（4c）迁入后，
  旧会话 jog 端点删除。

409 报文统一 `detail={"active": str | null, "message": str}`（active 字段供前端
渲染"被谁占用"，message 为可读文案）。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService
from embodied_agent.calibration.plane_session import PlaneCalibrationError, PlaneCalibrationService
from embodied_agent.gui.server import GuiServer
from embodied_agent.motion.executor import MotionManager
from embodied_agent.motion.flows.manual import jog_step_deltas
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.motion_hub import (
    MOTION_JOG_READY_MODULES,
    MOTION_MODULE_IDS,
    MotionBusyError,
)

# 强制接管仅对 debug 模块开放（issue #667 拍板"防误抢会话"的服务端兜底；
# 4b/4c 会话模块由流程自身 activate，无需 force，此限制跨期一致）
FORCE_TAKEOVER_MODULE = "debug"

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


def create_motion_control_router(
    gui: GuiServer,
    motion: MotionManager | None = None,
    *,
    homography_service: HomographySweepService | None = None,
    plane_service: PlaneCalibrationService | None = None,
) -> APIRouter:
    """创建统一运动控制路由。

    motion：共享 MotionManager（组合根注入）；homography_service / plane_service：
    标定会话服务（组合根 `create_calibration_session_services` 共享单例，4b 起
    会话模块 jog dispatch 到其公开 `jog` 方法）。未注入时 activate/deactivate 等
    互斥端点仍可用，对应模块 jog 返回 503（测试/独立运行形态）。
    """

    router = APIRouter()
    session_services = {
        "homography": homography_service,
        "plane": plane_service,
    }

    @router.get("/motion/active")
    async def motion_active():
        """当前激活模块 ID（面板轮询；null = 空闲）。"""
        return {"active": gui.motion_hub.active}

    @router.post("/motion/activate")
    async def motion_activate(req: MotionModuleRequest):
        if req.force and req.module != FORCE_TAKEOVER_MODULE:
            raise HTTPException(
                status_code=403,
                detail=f"强制接管仅对 {FORCE_TAKEOVER_MODULE} 模块开放（防误抢会话）",
            )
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
                detail=f"模块 {req.module} 尚未接入统一点动（已接入: {', '.join(MOTION_JOG_READY_MODULES)}；其余 4c 期迁移）",
            )
        # 会话模块（4b）：dispatch 到组合根注入的会话服务公开 jog 方法——
        # 步骤级放行守卫（homography sweep/review 拒绝等）保留在服务内，端点只翻译错误
        service = session_services.get(req.module)
        if service is not None:
            try:
                result = await service.jog(
                    axis=req.axis,
                    direction=req.direction,
                    translation_step_mm=req.translation_step_mm,
                )
            except (HomographySessionError, PlaneCalibrationError) as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
            return {**result, "module": req.module}
        if req.module != "debug":
            raise HTTPException(status_code=503, detail=f"模块 {req.module} 的会话服务未注入")
        if motion is None:
            raise HTTPException(status_code=503, detail="MotionManager 未注入")
        # axis/direction/步长 → 增量的映射复用 motion 层唯一实现（与旧 debug 端点共用）
        try:
            kind, deltas = jog_step_deltas(req.axis, req.direction, req.translation_step_mm, req.rotation_step_deg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        manual = await motion.manual()
        try:
            if kind == "translation":
                await manual.move_relative(*deltas)
                return {"ok": True, "module": req.module, "moved": {"dx": deltas[0], "dy": deltas[1], "dz": deltas[2]}}
            await manual.rotate_relative(*deltas)
            return {"ok": True, "module": req.module, "rotated": {"droll": deltas[0], "dpitch": deltas[1], "dyaw": deltas[2]}}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc

    return router


__all__ = [
    "MOTION_MODULE_IDS",
    "MotionJogRequest",
    "MotionModuleRequest",
    "create_motion_control_router",
]
