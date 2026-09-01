# SPDX-License-Identifier: Apache-2.0
"""机械臂调试路由（/api/debug/arm/*）。issue #67 / #82。

点位快捷 Goto/Save + 手动绝对位姿 GotoPose（XYZ mm + RPY 度 -> move_to/move_line_to）+
命令终端 Command（命令字符串分发到 service 方法，对标冒烟服务 13 条），
严格调用 RobotService 公开方法，不改业务状态。

软限幅（仅 Z 下限 = 极限层，issue #120）校验收口在 RobotService（issue #87）：本路由
不再自行预检，service 抛 ValueError 一律转 400。/limits 端点读写 AppConfig
（持久化到 .env），与设置页同一份配置。
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.config_committer import ConfigPatchError, ConfigPersistError
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.motion_hub import MotionBusyError, MotionControlHub
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from robot_protocol.pose import RobotPose, rpy_to_quaternion

# 机械臂通信/命令异常 -> 502（连接失败或机械臂报错）
_ARM_COMM_ERRORS = (ConnectionError, RobotCommandError)


class ArmDebugContext(Protocol):
    """机械臂调试路由所需的最窄服务上下文（组合根注入，不引 gui/agent 类型，issue #679）。

    AgentContext 结构性满足本协议（robot/motion 服务成员）；provider 返回 None
    = Agent 未启动 → 端点 503。
    """

    @property
    def robot(self) -> RobotService: ...

    @property
    def motion(self) -> MotionManager: ...


class GotoRequest(BaseModel):
    name: str


class SaveRequest(BaseModel):
    name: str


class LightRequest(BaseModel):
    on: bool


class LimitsRequest(BaseModel):
    z_lower_m: float | None = None


class GotoPoseRequest(BaseModel):
    x: float  # mm
    y: float  # mm
    z: float  # mm
    rx: float  # 度
    ry: float  # 度
    rz: float  # 度
    linear: bool = False  # True=movel（直线插值），False=movej（关节插值，默认）


class CommandRequest(BaseModel):
    command: str


def _parse_args(args: list[str], n: int, cmd: str) -> list[float]:
    """解析 n 个数值参数；数量不符或非数值抛 ValueError（端点转 400）。"""
    if len(args) != n:
        raise ValueError(f"{cmd} 需要 {n} 个参数")
    try:
        return [float(a) for a in args]
    except ValueError as exc:
        raise ValueError(f"{cmd} 参数非数值: {exc}") from exc


async def _dispatch_command(robot, motion, cmd: str, args: list[str]) -> str:
    """命令终端分发：运动命令经 ManualMotion，非运动命令仍用 RobotService。

    全部经 service 方法，不走裸 socket。未知命令返回 ERROR,UNKNOWN_CMD（不抛）；
    参数非法（数量/非数值）抛 ValueError，由端点转 400；软限幅越界由 service 抛
    ValueError，同样转 400。ROTATE_REL 是纯旋转、不改位置，service 不做限幅预检。
    """
    if cmd in ("MOVEJ", "MOVEL"):
        x, y, z, qw, qx, qy, qz = _parse_args(args, 7, cmd)
        pose = RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)
        if cmd == "MOVEJ":
            await motion.move_joint(pose)
        else:
            await motion.move_linear(pose)
        return "OK"
    if cmd == "MOVE_REL":
        dx, dy, dz = _parse_args(args, 3, cmd)
        await motion.move_relative(dx, dy, dz)
        return "OK"
    if cmd == "ROTATE_REL":
        dr, dp, dyaw = _parse_args(args, 3, cmd)
        await motion.rotate_relative(dr, dp, dyaw)
        return "OK"
    if cmd == "DESCEND":
        (d,) = _parse_args(args, 1, cmd)
        await motion.move_relative(0.0, 0.0, -d)
        return "OK"
    if cmd == "ASCEND":
        (d,) = _parse_args(args, 1, cmd)
        await motion.move_relative(0.0, 0.0, d)
        return "OK"
    if cmd == "GRIP":
        await robot.grip()
        return "OK"
    if cmd == "RELEASE":
        await robot.release()
        return "OK"
    if cmd == "LIGHT_ON":
        await robot.light(True)
        return "OK"
    if cmd == "LIGHT_OFF":
        await robot.light(False)
        return "OK"
    if cmd == "GETPOSE":
        p = await robot.get_pose()
        return f"POSE,{p.x},{p.y},{p.z},{p.qw},{p.qx},{p.qy},{p.qz}"
    return f"ERROR,UNKNOWN_CMD,{cmd}"


def create_arm_router(
    config: AppConfig,
    *,
    motion_hub: MotionControlHub,
    waypoints: WaypointManager,
    commit_config: Callable[[dict[str, Any]], Awaitable[Any]],
    context_provider: Callable[[], ArmDebugContext | None],
) -> APIRouter:
    """创建机械臂调试路由。Agent 未启动时端点返回 503。

    依赖经组合根（cli.py）窄参数注入（issue #679：不再穿透 GuiServer 与其
    `gui._orchestrator` 私有成员）：motion_hub=写端点激活闸、waypoints=/save
    存点、commit_config=/limits 配置事务提交、context_provider=请求期惰性取
    robot/motion 服务（None → 503）。

    写端点（goto/save/home/grip/release/light/goto_pose/command）经统一运动
    控制闸 `hub.require("debug")` 与 Agent 任务/标定等流程互斥（issue #667 期 4a
    显式激活语义）：debug 模块由用户在调试页点"激活本页控制"显式激活（或强制
    接管），不再按请求临时租占——消除"标定会话期间调试面板静默 409 却不知道被
    谁占用"的困惑（面板三态经 GET /api/motion/active 渲染占用者）。未激活/被他
    人占用返回 409（detail 形态与统一端点一致：{"active", "message"}）。只读/
    纯配置端点（pose/status/limits）不设闸，前端 250ms 串行轮询不受影响。
    旧 /jog 端点已删（issue #667 期 4c）：点动统一走 POST /api/motion/jog
    （axis→增量映射单点在 motion 层 jog_step_deltas，本文件不再复制分发）。

    config：AppConfig 活引用——/limits 读写软限幅字段，热加载（service 持有同一实例）。
    """

    async def _require_debug_module():
        try:
            motion_hub.require("debug")
        except MotionBusyError as exc:
            raise HTTPException(
                status_code=409,
                detail={"active": exc.active_id, "message": str(exc)},
            ) from exc
        yield

    # 写端点统一挂的激活闸依赖（防止与 Agent 任务/标定等流程并发控制机械臂）
    _arm_write_lock = [Depends(_require_debug_module)]

    # 独占锁不在 router 级挂：只读端点（pose/status/limits）需高频轮询，套锁会互相 409
    router = APIRouter(prefix="/arm")

    def _ctx() -> ArmDebugContext:
        context = context_provider()
        if context is None:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        return context

    @router.get("/pose")
    async def get_pose():
        """当前末端位姿（位置米 + 四元数 + RPY 度）。

        250ms 高频轮询：get_pose(logged=False) 静默执行，避免心跳刷屏业务日志。
        """
        try:
            p = await _ctx().robot.get_pose(logged=False)
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"机械臂通信失败: {exc}") from exc
        return {
            "x": p.x,
            "y": p.y,
            "z": p.z,
            "qw": p.qw,
            "qx": p.qx,
            "qy": p.qy,
            "qz": p.qz,
            "rx_deg": math.degrees(p.rx),
            "ry_deg": math.degrees(p.ry),
            "rz_deg": math.degrees(p.rz),
        }

    @router.get("/status")
    async def status():
        """机械臂连接状态。"""
        return {"connected": _ctx().robot.is_connected}

    @router.post("/goto", dependencies=_arm_write_lock)
    async def goto(req: GotoRequest):
        """移动到命名点位（透传 goto_waypoint；点位不存在/未示教 400）。"""
        try:
            await (await _ctx().motion.manual()).goto_named(req.name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc).strip("'")) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "name": req.name}

    @router.post("/save", dependencies=_arm_write_lock)
    async def save(req: SaveRequest):
        """把当前位姿存为命名点位（读 get_pose + WaypointManager.set）。"""
        pose = await _ctx().robot.get_pose()
        waypoints.set(req.name, pose)
        return {"ok": True, "name": req.name}

    @router.post("/home", dependencies=_arm_write_lock)
    async def home():
        """回原点。"""
        await (await _ctx().motion.recovery()).manual_home()
        return {"ok": True}

    @router.post("/grip", dependencies=_arm_write_lock)
    async def grip():
        """吸盘吸取。"""
        await _ctx().robot.grip()
        return {"ok": True}

    @router.post("/release", dependencies=_arm_write_lock)
    async def release():
        """吸盘释放。"""
        await _ctx().robot.release()
        return {"ok": True}

    @router.post("/light", dependencies=_arm_write_lock)
    async def light(req: LightRequest):
        """光源开关。"""
        await _ctx().robot.light(req.on)
        return {"ok": True, "on": req.on}

    @router.get("/limits")
    async def get_limits():
        """当前软限幅阈值（读 AppConfig，与设置页同一份）。限位唯一规则 = 目标 z ≥ z_lower_m。"""
        return {"z_lower_m": config.z_lower_m}

    @router.post("/limits")
    async def set_limits(req: LimitsRequest):
        """更新 z_lower_m（配置事务提交：验证 + 原子落盘；读 live 字段换内存即生效）。"""
        data = req.model_dump(exclude_none=True)  # 仅传需改字段
        if data:
            try:
                await commit_config(data)
            except ConfigPatchError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except ConfigPersistError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"z_lower_m": config.z_lower_m}

    @router.post("/goto_pose", dependencies=_arm_write_lock)
    async def goto_pose(req: GotoPoseRequest):
        """按绝对 XYZ(mm) + RPY(度) 直接到位：构 RobotPose 后调 move_to/move_line_to。

        软限幅预检在 RobotService 内，越界 ValueError 转 400。默认 movej，linear=True 走 movel。
        与 /goto（命名点位）最终都走 move_to，只是省去查表、改用输入位姿。
        """
        ctx = _ctx()
        motion = await ctx.motion.manual()
        x_m = req.x / 1000.0
        y_m = req.y / 1000.0
        z_m = req.z / 1000.0
        qw, qx, qy, qz = rpy_to_quaternion(math.radians(req.rx), math.radians(req.ry), math.radians(req.rz))
        pose = RobotPose(x=x_m, y=y_m, z=z_m, qw=qw, qx=qx, qy=qy, qz=qz)
        try:
            if req.linear:
                await motion.move_linear(pose)
            else:
                await motion.move_joint(pose)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
        return {
            "ok": True,
            "linear": req.linear,
            "pose": {"x": pose.x, "y": pose.y, "z": pose.z, "qw": pose.qw, "qx": pose.qx, "qy": pose.qy, "qz": pose.qz},
        }

    @router.post("/command", dependencies=_arm_write_lock)
    async def command(req: CommandRequest):
        """命令终端：解析命令字符串分发到 RobotService 方法（对标冒烟服务 13 条）。

        全部经 service 方法，不走裸 socket。未知命令返回 ERROR,UNKNOWN_CMD（200）；
        参数非法/越界 400；通信异常 502。
        """
        ctx = _ctx()
        robot = ctx.robot
        motion = await ctx.motion.manual()
        parts = req.command.split(",")
        cmd = parts[0].strip().upper()
        args = parts[1:]
        try:
            response = await _dispatch_command(robot, motion, cmd, args)
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"机械臂通信失败: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"response": response}

    return router
