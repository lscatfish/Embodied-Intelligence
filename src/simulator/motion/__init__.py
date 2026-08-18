"""运动子包（issue #527）：运动执行器（motion/motion_executor）——五档时长/插值/碰撞钳制/STOP，deep module。"""

from simulator.motion.motion_executor import (
    DEFAULT_STEP_HZ,
    MOTION_PROFILES,
    MotionExecutor,
    MotionOutcome,
    normalize_quaternion,
)

__all__ = [
    "DEFAULT_STEP_HZ",
    "MOTION_PROFILES",
    "MotionExecutor",
    "MotionOutcome",
    "normalize_quaternion",
]
