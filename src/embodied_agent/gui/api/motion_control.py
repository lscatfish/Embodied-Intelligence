# SPDX-License-Identifier: Apache-2.0
"""统一运动控制 REST adapter（/api/motion/*，issue #667 期 4，4c 终态）。

与运动配置路由（api/motion.py）同前缀共存：本文件只管模块激活互斥与统一点动，
不含配置读写。端点：

- GET  /motion/active：当前激活模块 ID（面板轮询，渲染三态）；心跳必须带
  身份（issue #667 期 4c 评审修复）：`?holder=<module>` 声明轮询者模块，
  仅当轮询者 = debug 且 debug 恰为当前持有者时续租（页面在场即轮询即
  心跳）；其他模块与无参数调用只读不续——切页后 debug 租约超时自然释放；
- GET  /motion/step-options：各会话模块离散步长档位表（issue #704 前后端
  单源——后端 *_STEPS_* 常量唯一事实来源，前端步长下拉经此获取）；
- POST /motion/activate {module, force?}：激活（幂等；冲突 409 + active）；
  force=True 强制接管仅对 debug 模块开放（其余 403），写审计日志；
- POST /motion/deactivate {module}：释放（仅持有者生效）；
- POST /motion/jog {module, axis, direction, translation_step_mm?, rotation_step_deg?}：
  统一 6DOF 点动入口闸——hub.require(module) 后按模块路由：
  debug → `MotionManager.manual()`（axis→增量映射复用 motion 层唯一实现
  flows/manual.py::jog_step_deltas）；homography/plane/placement/verticality →
  组合根注入的会话服务公开 `jog` 方法（期 3 的步骤级放行守卫——如 sweep/review
  扫点期间拒绝、placement 仅 manual 步放行——保留在服务内，端点只做错误翻译，
  不重实现 jog 逻辑；各服务 jog 签名的步长参数不同，按模块分派传参）。
  compensation 无人工点动语义（会话内运动是全自动抓放编排），不在接入词表，
  调用一律 400。旧会话旁路 jog 端点（/calibration/{homography,plane}/jog(+_steps)、
  /verticality/session/jog、/placement-correction/session/jog、/api/debug/arm/jog）
  已随前端全量切统一通道删除（4c 少兼容收官）。

409 报文统一 `detail={"active": str | null, "message": str}`（active 字段供前端
渲染"被谁占用"，message 为可读文案）。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.placement.session import (
    ROTATION_STEPS_DEG as PLACEMENT_ROTATION_STEPS_DEG,
)
from embodied_agent.calibration.placement.session import (
    TRANSLATION_STEPS_MM,
    PlacementCorrectionError,
    PlacementCorrectionService,
)
from embodied_agent.calibration.plane.session import PlaneCalibrationError, PlaneCalibrationService
from embodied_agent.calibration.tool.session import ToolCalibrationError, ToolCalibrationService
from embodied_agent.calibration.verticality.session import (
    ROTATION_STEPS_DEG as VERTICALITY_ROTATION_STEPS_DEG,
)
from embodied_agent.calibration.verticality.session import (
    VerticalityCalibrationError,
    VerticalityCalibrationService,
)
from embodied_agent.gui.server import GuiServer
from embodied_agent.motion.executor import MotionManager
from embodied_agent.motion.flows.manual import jog_step_deltas
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.motion_hub import (
    MOTION_JOG_READY_MODULES,
    MOTION_MODULE_IDS,
    MotionBusyError,
    MotionControlHub,
)

# 强制接管仅对 debug 模块开放（issue #667 拍板"防误抢会话"的服务端兜底；
# 会话模块由流程自身 activate，无需 force，此限制跨期一致）
FORCE_TAKEOVER_MODULE = "debug"

# 离散步长档位表（issue #704 前后端单源）：后端各会话 *_STEPS_* 常量是唯一事实
# 来源（服务端 jog 对档位精确匹配，非等距），前端步长下拉经 GET /motion/step-options
# 获取——改档只动会话常量，不再双端同步。homography/plane（闭区间校验）与 debug
# 无离散档位，不在表内（前端保持滑块）。
MODULE_STEP_OPTIONS = {
    "placement": {
        "translation": list(TRANSLATION_STEPS_MM),
        "rotation": list(PLACEMENT_ROTATION_STEPS_DEG),
    },
    "verticality": {"rotation": list(VERTICALITY_ROTATION_STEPS_DEG)},
}

_ARM_COMM_ERRORS = (ConnectionError, RobotCommandError)

# 会话服务业务错误（端点只翻译状态码，不改写 detail）
_SESSION_ERRORS = (
    HomographySessionError,
    PlaneCalibrationError,
    PlacementCorrectionError,
    ToolCalibrationError,
    VerticalityCalibrationError,
)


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


def require_motion_module(hub: MotionControlHub, module_id: str = "debug"):
    """构造运动闸 FastAPI 依赖（issue #1062）：操作员快捷移动端点复用。

    `/api/waypoints/goto` 与 `/api/zones/goto` 等 debug 语义的移动端点挂本依赖，
    未激活/被他人占用（含 Agent 任务、各标定会话）一律 409，detail 形态与统一
    端点一致（`{"active", "message"}`，与 /api/debug/arm/* 写端点同范式）。
    """

    async def _require_module():
        try:
            hub.require(module_id)
        except MotionBusyError as exc:
            raise HTTPException(status_code=409, detail=_busy_detail(exc)) from exc
        yield

    return _require_module


def _dispatch_session_jog(module: str, service, req: MotionJogRequest):
    """按各会话服务 jog 签名分派传参（步长参数面因会话语义而异）。

    plane/tool 仅平移（translation_step_mm）；placement 平移+旋转双步长；
    verticality 仅旋转（rotation_step_deg）。
    """
    if module == "placement":
        return service.jog(
            axis=req.axis,
            direction=req.direction,
            translation_step_mm=req.translation_step_mm,
            rotation_step_deg=req.rotation_step_deg,
        )
    if module == "verticality":
        return service.jog(axis=req.axis, direction=req.direction, rotation_step_deg=req.rotation_step_deg)
    return service.jog(axis=req.axis, direction=req.direction, translation_step_mm=req.translation_step_mm)


def create_motion_control_router(
    gui: GuiServer,
    motion: MotionManager | None = None,
    *,
    plane_service: PlaneCalibrationService | None = None,
    placement_service: PlacementCorrectionService | None = None,
    verticality_service: VerticalityCalibrationService | None = None,
    tool_service: ToolCalibrationService | None = None,
) -> APIRouter:
    """创建统一运动控制路由。

    motion：共享 MotionManager（组合根注入）；会话服务（组合根共享单例，
    会话模块 jog dispatch 到其公开 `jog` 方法）。未注入时 activate/deactivate 等
    互斥端点仍可用，对应模块 jog 返回 503（测试/独立运行形态）。
    homography 无人工点动语义（issue #735：会话内 jog 随 tip 步退役），不在 jog
    接入词表（调用一律 400，与 compensation 同口径）。
    """

    router = APIRouter()
    session_services = {
        "plane": plane_service,
        "placement": placement_service,
        "verticality": verticality_service,
        "tool": tool_service,
    }

    @router.get("/motion/active")
    async def motion_active(holder: str | None = None):
        """当前激活模块 ID（面板轮询；null = 空闲）。

        心跳必须带身份（issue #667 期 4c 评审修复）：`holder` 声明轮询者模块，
        仅当轮询者 = debug 且 debug 恰为当前持有者时续租——持有页面在场即轮询
        即心跳；其他模块与无参数调用只读不续（切到别的页面后 debug 租约
        10s 超时自然释放，避免任意页面轮询给 debug 跨页续命）。
        """
        hub = gui.motion_hub
        if holder == "debug" and hub.active == "debug":
            hub.heartbeat("debug")
        return {"active": hub.active}

    @router.get("/motion/step-options")
    async def motion_step_options():
        """各会话模块的离散步长档位表（issue #704 前后端单源；前端步长下拉数据源）。

        形状：``{module: {translation?: [...], rotation?: [...]}}``——登记的模块步长
        用下拉；不在表内的模块（homography/plane/debug）保持滑块（闭区间/自由值）。
        """
        return MODULE_STEP_OPTIONS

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
                detail=f"模块 {req.module} 无统一点动通道（已接入: {', '.join(MOTION_JOG_READY_MODULES)}；compensation 会话为全自动编排，无人工点动）",
            )
        # 会话模块：dispatch 到组合根注入的会话服务公开 jog 方法——
        # 步骤级放行守卫（homography sweep/review 拒绝、placement 仅 manual 步等）
        # 保留在服务内，端点只翻译错误
        service = session_services.get(req.module)
        if service is not None:
            try:
                result = await _dispatch_session_jog(req.module, service, req)
            except _SESSION_ERRORS as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
            return {**result, "module": req.module}
        if req.module != "debug":
            raise HTTPException(status_code=503, detail=f"模块 {req.module} 的会话服务未注入")
        if motion is None:
            raise HTTPException(status_code=503, detail="MotionManager 未注入")
        # axis/direction/步长 → 增量的映射复用 motion 层唯一实现（jog_step_deltas）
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
            return {
                "ok": True,
                "module": req.module,
                "rotated": {"droll": deltas[0], "dpitch": deltas[1], "dyaw": deltas[2]},
            }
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
    "require_motion_module",
]
