"""机械臂调试路由（/api/debug/arm/*）。issue #67 / #82。

笛卡尔 6 自由度 jog（XYZ ± 平移 + RPY ± 旋转）+ 点位快捷 Goto/Save +
手动绝对位姿 GotoPose（XYZ mm + RPY 度 -> move_to/move_line_to）+
命令终端 Command（命令字符串分发到 service 方法，对标冒烟服务 13 条），
严格调用 RobotService 公开方法，不改业务状态。

软限幅（仅 Z 下限 = 极限层，issue #120）校验收口在 RobotService（issue #87）：本路由
不再自行预检，service 抛 ValueError 一律转 400。/limits 端点读写 AppConfig
（持久化到 .env），与设置页同一份配置。
"""

from __future__ import annotations

import asyncio
import math

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.config_committer import ConfigPatchError, ConfigPersistError
from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.operation_gate import RobotOperationBusyError
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion

_TRANS_AXES = ("x", "y", "z")
_ROT_AXES = ("roll", "pitch", "yaw")

# 机械臂通信/命令异常 -> 502（连接失败或机械臂报错）
_ARM_COMM_ERRORS = (ConnectionError, RobotCommandError)


class JogRequest(BaseModel):
    axis: str  # x/y/z/roll/pitch/yaw
    dir: int  # +1 / -1
    step: float  # 平移轴:mm；旋转轴:度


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


def create_arm_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建机械臂调试路由。Agent 未启动时端点返回 503。

    独占锁只挂在会下发运动/硬件命令的写端点（jog/goto/save/home/grip/release/light/
    goto_pose/command），防止与 Agent 任务等流程并发控制机械臂；只读/纯配置端点
    （pose/status/limits）不占用锁，否则前端 250ms 并行轮询 pose+status 会互相 409、
    并把锁误占导致用户操作报"被 debug:xxx 占用"。

    config：AppConfig 活引用——/limits 读写软限幅字段，热加载（service 持有同一实例）。
    """

    async def _exclusive_robot_operation():
        gate = getattr(gui, "robot_operation_gate", None)
        if gate is None:
            yield
            return
        owner = f"debug:{id(asyncio.current_task())}"
        try:
            gate.acquire(owner)
        except RobotOperationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        try:
            yield
        finally:
            gate.release(owner)

    # 写端点统一挂的独占锁依赖（防止与 Agent 任务/标定等流程并发控制机械臂）
    _arm_write_lock = [Depends(_exclusive_robot_operation)]

    # 独占锁不在 router 级挂：只读端点（pose/status/limits）需高频轮询，套锁会互相 409
    router = APIRouter(prefix="/arm")

    def _ctx():
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        return gui._orchestrator.ctx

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

    @router.post("/jog", dependencies=_arm_write_lock)
    async def jog(req: JogRequest):
        """点按一步：平移轴 step=mm->m 调 move_rel；旋转轴 step=度->弧度调 rotate_rel。

        软限幅预检在 RobotService.move_rel 内（读当前位姿算目标），越界 ValueError 转 400。
        """
        ctx = _ctx()
        motion = await ctx.motion.manual()
        if req.dir not in (1, -1):
            raise HTTPException(status_code=400, detail="dir 必须为 +1 或 -1")
        if req.axis in _TRANS_AXES:
            step_m = req.step / 1000.0
            dx = req.dir * step_m if req.axis == "x" else 0.0
            dy = req.dir * step_m if req.axis == "y" else 0.0
            dz = req.dir * step_m if req.axis == "z" else 0.0
            try:
                await motion.move_relative(dx, dy, dz)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
            return {"ok": True, "axis": req.axis, "moved": {"dx": dx, "dy": dy, "dz": dz}}
        if req.axis in _ROT_AXES:
            step_rad = math.radians(req.step)
            d = req.dir * step_rad
            dr = d if req.axis == "roll" else 0.0
            dp = d if req.axis == "pitch" else 0.0
            dyaw = d if req.axis == "yaw" else 0.0
            try:
                await motion.rotate_relative(dr, dp, dyaw)
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"旋转失败: {exc}") from exc
            return {"ok": True, "axis": req.axis, "rotated": {"droll": dr, "dpitch": dp, "dyaw": dyaw}}
        raise HTTPException(status_code=400, detail=f"非法 axis: {req.axis}（应为 x/y/z/roll/pitch/yaw）")

    @router.post("/goto", dependencies=_arm_write_lock)
    async def goto(req: GotoRequest):
        """移动到命名点位（透传 goto_waypoint；点位不存在 400）。"""
        try:
            await (await _ctx().motion.manual()).goto_named(req.name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc).strip("'")) from exc
        return {"ok": True, "name": req.name}

    @router.post("/save", dependencies=_arm_write_lock)
    async def save(req: SaveRequest):
        """把当前位姿存为命名点位（读 get_pose + WaypointManager.set）。"""
        pose = await _ctx().robot.get_pose()
        gui.waypoints.set(req.name, pose)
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
                await gui.commit_config(data)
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
