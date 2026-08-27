# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板机械臂控制路由（issue #868）：机械臂点动/直达（2 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`executor`/`world` 闭包变量 → `ctx.` 前缀
机械改写，handler 内部逻辑一字不改（HTTP 面零变化）。复用注入的 MotionExecutor
（issue #457，与 TCP 通道同一实例）；TCP 协议零改动。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from simulator.motion.motion_executor import MOTION_PROFILES

if TYPE_CHECKING:
    from simulator.web.app import PanelContext

# 机械臂点动轴/挡位常量（issue #457，端点校验用；与 net/robot_server ROTATE_REL 同口径）
JOG_TRANS_AXES = frozenset({"x", "y", "z"})
JOG_ROT_AXES = frozenset({"rx", "ry", "rz"})
GEAR_NAMES = frozenset(name for name, *_ in MOTION_PROFILES)


class _JogRequest(BaseModel):
    """点动请求：axis + 方向 + 步长（平移 mm / 旋转 °）+ 速度挡位。"""

    axis: str
    dir: int
    step: float = 0.5
    gear: str = "MEDIUM"


class _GotoRequest(BaseModel):
    """目标位姿直达：x/y/z 米 + rx/ry/rz 度（Z-Y-X 序 RPY），固定 FAST 挡。"""

    x: float
    y: float
    z: float
    rx: float = 0.0
    ry: float = 0.0
    rz: float = 0.0


def register_arm_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册机械臂控制域 2 端点（issue #457，复用 MotionExecutor；TCP 协议零改动）。"""

    @router.post("/api/arm/jog")
    async def arm_jog(body: _JogRequest) -> dict:
        """点动：相对当前法兰走一步。

        axis ∈ {x, y, z, rx, ry, rz}；dir ∈ {+1, -1}；step 平移为毫米、旋转为度
        （默认 0.5）；gear 五挡（默认 MEDIUM）。平移 = 当前位姿 + dir·step（米）；
        旋转 = ROTATE_REL 同口径——RPY 增量 Z-Y-X 序叠加当前姿态（rpy_to_quaternion）。
        运动中再发命令经执行器串行锁排队（与 TCP 同语义）。**锁场景不锁臂**：场景锁
        不影响本端点。未注入 executor 时 503。
        """
        if ctx.executor is None:
            raise HTTPException(status_code=503, detail="未注入 MotionExecutor，机械臂控制不可用")
        if body.axis not in JOG_TRANS_AXES and body.axis not in JOG_ROT_AXES:
            raise HTTPException(status_code=400, detail=f"未知点动轴: {body.axis}")
        if body.dir not in (-1, 1):
            raise HTTPException(status_code=400, detail=f"点动方向 dir 必须为 +1 或 -1: {body.dir}")
        if body.gear not in GEAR_NAMES:
            raise HTTPException(status_code=400, detail=f"未知运动挡位: {body.gear}")
        if body.step <= 0:
            raise HTTPException(status_code=400, detail=f"点动步长必须为正: {body.step}")
        current = ctx.world.toolhead.flange
        if body.axis in JOG_TRANS_AXES:
            offset = {"x": current.x, "y": current.y, "z": current.z}
            offset[body.axis] += body.dir * body.step / 1000.0  # mm → 米
            target = RobotPose(
                x=offset["x"],
                y=offset["y"],
                z=offset["z"],
                qw=current.qw,
                qx=current.qx,
                qy=current.qy,
                qz=current.qz,
            )
        else:
            # ROTATE_REL 同口径：RPY 增量 Z-Y-X 序叠加当前姿态（docs/design/coordinate-system.md §1）
            rpy = [current.rx, current.ry, current.rz]
            rpy[{"rx": 0, "ry": 1, "rz": 2}[body.axis]] += math.radians(body.dir * body.step)
            qw, qx, qy, qz = rpy_to_quaternion(rpy[0], rpy[1], rpy[2])
            target = RobotPose(x=current.x, y=current.y, z=current.z, qw=qw, qx=qx, qy=qy, qz=qz)
        outcome = await ctx.executor.move_to(target, body.gear)
        if outcome.status == "out_of_radius":
            raise HTTPException(status_code=409, detail="目标位姿超出工作半径，运动未启动")
        return ctx.view()

    @router.post("/api/arm/goto")
    async def arm_goto(body: _GotoRequest) -> dict:
        """目标位姿直达：XYZ 米 + RX/RY/RZ 度（Z-Y-X 序 RPY，rpy_to_quaternion），**固定 FAST 挡**。

        与真机 GUI ArmMovePanel 的 manualPose 输入口径一致（前端 UI 用 mm/° 展示，
        米制换算在前端 panel_logic.gotoRequest）。场景锁不影响本端点。
        """
        if ctx.executor is None:
            raise HTTPException(status_code=503, detail="未注入 MotionExecutor，机械臂控制不可用")
        qw, qx, qy, qz = rpy_to_quaternion(math.radians(body.rx), math.radians(body.ry), math.radians(body.rz))
        target = RobotPose(x=body.x, y=body.y, z=body.z, qw=qw, qx=qx, qy=qy, qz=qz)
        outcome = await ctx.executor.move_to(target, "FAST")
        if outcome.status == "out_of_radius":
            raise HTTPException(status_code=409, detail="目标位姿超出工作半径，运动未启动")
        return ctx.view()
