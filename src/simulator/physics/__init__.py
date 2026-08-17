"""仿真物理引擎封装包（issue #444，ADR 0019）。

物理引擎服务对象 PhysicsWorld（mujoco 封装：程序化建模 + 固定 dt 步进 + 位姿读写 +
weld 约束 + 接触查询）与常驻后台 tick 薄驱动 PhysicsTicker。

封装纪律：mujoco 原生对象（MjSpec/MjModel/MjData/...）不进入包外可见的签名与返回值，
对外只暴露高阶服务对象方法与仓库自有类型（RobotPose / ContactReport），保证引擎可替换。

纯 Python、无 I/O、无 asyncio，与 entities/world 同级纪律。

坐标约定：引擎世界系 = 机器人基坐标系（docs/design/coordinate-system.md），
右手系、Z 轴向上、单位米。
"""

from simulator.physics.ticker import PhysicsTicker
from simulator.physics.world import BLOCK_HALF_EDGE, ContactReport, PhysicsWorld

__all__ = [
    "BLOCK_HALF_EDGE",
    "ContactReport",
    "PhysicsTicker",
    "PhysicsWorld",
]
