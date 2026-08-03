"""按业务流程划分的运动语义接口。"""

from embodied_agent.motion.flows.color_debug import ColorDebugMotion
from embodied_agent.motion.flows.homography import HomographyMotion
from embodied_agent.motion.flows.manual import ManualMotion
from embodied_agent.motion.flows.placement import PlacementMotion
from embodied_agent.motion.flows.recovery import RecoveryMotion
from embodied_agent.motion.flows.task1 import Task1Motion
from embodied_agent.motion.flows.task2 import Task2Motion

__all__ = [
    "ColorDebugMotion",
    "HomographyMotion",
    "ManualMotion",
    "PlacementMotion",
    "RecoveryMotion",
    "Task1Motion",
    "Task2Motion",
]
