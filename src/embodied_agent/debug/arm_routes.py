"""机械臂调试路由（/api/debug/arm/*）。issue #67。

笛卡尔 6 自由度 jog（XYZ ± 平移 + RPY ± 旋转）+ 点位快捷 Goto/Save，
严格调用 RobotService 公开方法，不改业务状态。
"""

from __future__ import annotations

import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.client import RobotCommandError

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

    @router.post("/jog_stop")
    async def jog_stop():
        """长按松手即停：透传 robot.stop（急停当前运动）。

        长按连续由前端定时循环调 /jog 实现；松手时前端停循环并调本端点下发 STOP。
        """
        await _ctx().robot.stop()
        return {"ok": True}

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

    return router
