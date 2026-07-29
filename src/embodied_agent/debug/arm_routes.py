"""机械臂调试路由（/api/debug/arm/*）。issue #67 / #82。

笛卡尔 6 自由度 jog（XYZ ± 平移 + RPY ± 旋转）+ 点位快捷 Goto/Save +
手动绝对位姿 GotoPose（XYZ mm + RPY 度 -> move_to/move_line_to）+
命令终端 Command（命令字符串分发到 service 方法，对标冒烟服务 13 条），
严格调用 RobotService 公开方法，不改业务状态。
"""

from __future__ import annotations

import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion

# 软限幅默认阈值（可通过 /limits 端点运行时调节；上机按实际台面/空间调整）
_DEFAULT_XY_RADIUS_M = 0.85  # AUBO-i5 臂展 ~0.924m，留余量
_DEFAULT_Z_LOWER_M = 0.0

_TRANS_AXES = ("x", "y", "z")
_ROT_AXES = ("roll", "pitch", "yaw")

# 机械臂通信/命令异常 -> 502（连接失败或机械臂报错）
_ARM_COMM_ERRORS = (ConnectionError, RobotCommandError)


class JogRequest(BaseModel):
    axis: str  # x/y/z/roll/pitch/yaw
    dir: int  # +1 / -1
    step: float  # 平移轴:mm；旋转轴:度


class SpeedRequest(BaseModel):
    v: float  # m/s


class GotoRequest(BaseModel):
    name: str


class SaveRequest(BaseModel):
    name: str


class LightRequest(BaseModel):
    on: bool


class LimitsRequest(BaseModel):
    xy_radius_m: float | None = None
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


def _check_soft_limits(x_m: float, y_m: float, z_m: float, limits: dict[str, float]) -> None:
    """软限幅预检：XY 半径 + Z 下限。越界抛 ValueError（端点转 400）。"""
    if math.hypot(x_m, y_m) > limits["xy_radius_m"]:
        raise ValueError(f"越界：XY({x_m:.3f},{y_m:.3f}) 超 {limits['xy_radius_m']}m")
    if z_m < limits["z_lower_m"]:
        raise ValueError(f"越界：Z {z_m:.3f} 低于下限 {limits['z_lower_m']}m")


async def _check_rel_target(robot, dx: float, dy: float, dz: float, limits: dict[str, float]) -> None:
    """相对运动前读当前位姿，算目标并软限幅预检。"""
    pose = await robot.get_pose()
    _check_soft_limits(pose.x + dx, pose.y + dy, pose.z + dz, limits)


def _parse_args(args: list[str], n: int, cmd: str) -> list[float]:
    """解析 n 个数值参数；数量不符或非数值抛 ValueError（端点转 400）。"""
    if len(args) != n:
        raise ValueError(f"{cmd} 需要 {n} 个参数")
    try:
        return [float(a) for a in args]
    except ValueError as exc:
        raise ValueError(f"{cmd} 参数非数值: {exc}") from exc


async def _dispatch_command(robot, cmd: str, args: list[str], limits: dict[str, float]) -> str:
    """命令终端分发：把命令字符串映射到 RobotService 方法（对标冒烟服务 13 条）。

    全部经 service 方法，不走裸 socket。未知命令返回 ERROR,UNKNOWN_CMD（不抛）；
    参数非法（数量/非数值/越界）抛 ValueError，由端点转 400。
    ROTATE_REL 是纯旋转、不改位置，故不做 XY/Z 软限幅预检。
    """
    if cmd in ("MOVEJ", "MOVEL"):
        x, y, z, qw, qx, qy, qz = _parse_args(args, 7, cmd)
        _check_soft_limits(x, y, z, limits)
        pose = RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)
        if cmd == "MOVEJ":
            await robot.move_to(pose)
        else:
            await robot.move_line_to(pose)
        return "OK"
    if cmd == "MOVE_REL":
        dx, dy, dz = _parse_args(args, 3, cmd)
        await _check_rel_target(robot, dx, dy, dz, limits)
        await robot.move_rel(dx, dy, dz)
        return "OK"
    if cmd == "ROTATE_REL":
        dr, dp, dyaw = _parse_args(args, 3, cmd)
        await robot.rotate_rel(dr, dp, dyaw)
        return "OK"
    if cmd == "DESCEND":
        (d,) = _parse_args(args, 1, cmd)
        await _check_rel_target(robot, 0.0, 0.0, -d, limits)
        await robot.move_rel(0.0, 0.0, -d)
        return "OK"
    if cmd == "ASCEND":
        (d,) = _parse_args(args, 1, cmd)
        await _check_rel_target(robot, 0.0, 0.0, d, limits)
        await robot.move_rel(0.0, 0.0, d)
        return "OK"
    if cmd == "HOME":
        await robot.go_home()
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
    if cmd == "SPEED":
        (v,) = _parse_args(args, 1, cmd)
        await robot.set_speed(v)
        return "OK"
    return f"ERROR,UNKNOWN_CMD,{cmd}"


def create_arm_router(gui: GuiServer) -> APIRouter:
    """创建机械臂调试路由。Agent 未启动时端点返回 503。"""
    router = APIRouter(prefix="/arm")
    # 运行时可调的软限幅阈值（/limits 端点读写）
    limits: dict[str, float] = {"xy_radius_m": _DEFAULT_XY_RADIUS_M, "z_lower_m": _DEFAULT_Z_LOWER_M}

    def _ctx():
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        return gui._orchestrator.ctx

    @router.get("/pose")
    async def get_pose():
        """当前末端位姿（位置米 + 四元数 + RPY 度）。"""
        try:
            p = await _ctx().robot.get_pose()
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

    @router.post("/jog")
    async def jog(req: JogRequest):
        """点按一步：平移轴 step=mm->m 调 move_rel；旋转轴 step=度->弧度调 rotate_rel。

        平移轴 jog 前软限幅预检（XY 半径 / Z 下限），越界返回 400。
        """
        ctx = _ctx()
        robot = ctx.robot
        if req.dir not in (1, -1):
            raise HTTPException(status_code=400, detail="dir 必须为 +1 或 -1")
        if req.axis in _TRANS_AXES:
            step_m = req.step / 1000.0
            try:
                pose = await robot.get_pose()
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"读取位姿失败: {exc}") from exc
            nx, ny, nz = pose.x, pose.y, pose.z
            if req.axis == "x":
                nx += req.dir * step_m
            elif req.axis == "y":
                ny += req.dir * step_m
            else:
                nz += req.dir * step_m
            if math.hypot(nx, ny) > limits["xy_radius_m"]:
                raise HTTPException(status_code=400, detail=f"越界：XY({nx:.3f},{ny:.3f}) 超 {limits['xy_radius_m']}m")
            if nz < limits["z_lower_m"]:
                raise HTTPException(status_code=400, detail=f"越界：Z {nz:.3f} 低于下限 {limits['z_lower_m']}m")
            dx = req.dir * step_m if req.axis == "x" else 0.0
            dy = req.dir * step_m if req.axis == "y" else 0.0
            dz = req.dir * step_m if req.axis == "z" else 0.0
            try:
                await robot.move_rel(dx, dy, dz)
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
                await robot.rotate_rel(dr, dp, dyaw)
            except _ARM_COMM_ERRORS as exc:
                raise HTTPException(status_code=502, detail=f"旋转失败: {exc}") from exc
            return {"ok": True, "axis": req.axis, "rotated": {"droll": dr, "dpitch": dp, "dyaw": dyaw}}
        raise HTTPException(status_code=400, detail=f"非法 axis: {req.axis}（应为 x/y/z/roll/pitch/yaw）")

    @router.post("/speed")
    async def set_speed(req: SpeedRequest):
        """设置末端速度（m/s）。"""
        await _ctx().robot.set_speed(req.v)
        return {"ok": True, "v": req.v}

    @router.post("/goto")
    async def goto(req: GotoRequest):
        """移动到命名点位（透传 goto_waypoint；点位不存在 400）。"""
        try:
            await _ctx().robot.goto_waypoint(req.name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc).strip("'")) from exc
        return {"ok": True, "name": req.name}

    @router.post("/save")
    async def save(req: SaveRequest):
        """把当前位姿存为命名点位（读 get_pose + WaypointManager.set）。"""
        pose = await _ctx().robot.get_pose()
        gui.waypoints.set(req.name, pose)
        return {"ok": True, "name": req.name}

    @router.post("/home")
    async def home():
        """回原点。"""
        await _ctx().robot.go_home()
        return {"ok": True}

    @router.post("/grip")
    async def grip():
        """吸盘吸取。"""
        await _ctx().robot.grip()
        return {"ok": True}

    @router.post("/release")
    async def release():
        """吸盘释放。"""
        await _ctx().robot.release()
        return {"ok": True}

    @router.post("/light")
    async def light(req: LightRequest):
        """光源开关。"""
        await _ctx().robot.light(req.on)
        return {"ok": True, "on": req.on}

    @router.get("/limits")
    async def get_limits():
        """当前软限幅阈值。"""
        return dict(limits)

    @router.post("/limits")
    async def set_limits(req: LimitsRequest):
        """更新软限幅阈值（仅传需改字段；运行时生效，不持久化）。"""
        if req.xy_radius_m is not None:
            limits["xy_radius_m"] = req.xy_radius_m
        if req.z_lower_m is not None:
            limits["z_lower_m"] = req.z_lower_m
        return dict(limits)

    @router.post("/goto_pose")
    async def goto_pose(req: GotoPoseRequest):
        """按绝对 XYZ(mm) + RPY(度) 直接到位：构 RobotPose 后调 move_to/move_line_to。

        软限幅预检（XY 半径 / Z 下限），越界 400。默认 movej，linear=True 走 movel。
        与 /goto（命名点位）最终都走 move_to，只是省去查表、改用输入位姿。
        """
        ctx = _ctx()
        robot = ctx.robot
        x_m = req.x / 1000.0
        y_m = req.y / 1000.0
        z_m = req.z / 1000.0
        try:
            _check_soft_limits(x_m, y_m, z_m, limits)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        qw, qx, qy, qz = rpy_to_quaternion(math.radians(req.rx), math.radians(req.ry), math.radians(req.rz))
        pose = RobotPose(x=x_m, y=y_m, z=z_m, qw=qw, qx=qx, qy=qy, qz=qz)
        try:
            if req.linear:
                await robot.move_line_to(pose)
            else:
                await robot.move_to(pose)
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"运动失败: {exc}") from exc
        return {
            "ok": True,
            "linear": req.linear,
            "pose": {"x": pose.x, "y": pose.y, "z": pose.z, "qw": pose.qw, "qx": pose.qx, "qy": pose.qy, "qz": pose.qz},
        }

    @router.post("/command")
    async def command(req: CommandRequest):
        """命令终端：解析命令字符串分发到 RobotService 方法（对标冒烟服务 14 条）。

        全部经 service 方法，不走裸 socket。未知命令返回 ERROR,UNKNOWN_CMD（200）；
        参数非法/越界 400；通信异常 502。
        """
        ctx = _ctx()
        robot = ctx.robot
        parts = req.command.split(",")
        cmd = parts[0].strip().upper()
        args = parts[1:]
        try:
            response = await _dispatch_command(robot, cmd, args, limits)
        except _ARM_COMM_ERRORS as exc:
            raise HTTPException(status_code=502, detail=f"机械臂通信失败: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"response": response}

    return router
