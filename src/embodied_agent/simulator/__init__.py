"""仿真世界模型与坐标骨架（issue #403）。

纯 Python、无 I/O、无 asyncio 的世界数据模型，供渲染器 / TCP 服务 / Web 面板复用。
坐标约定严格遵守 docs/design/coordinate-system.md。
"""

from embodied_agent.simulator.entities import (
    BLOCK_EDGE,
    SLOT_COLORS,
    TRAY_SLOT_HALF,
    TRAY_SLOT_PITCH,
    Block,
    BlockColor,
    BlockState,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
)
from embodied_agent.simulator.errors import (
    EmptyGripperError,
    GripperBusyError,
    SimulatorError,
    SpringOverCompressionError,
    WorkRadiusExceededError,
)
from embodied_agent.simulator.layout import default_world
from embodied_agent.simulator.spring import (
    FLANGE_DOWN_QUATERNION,
    SUCTION_MAX_COMPRESSION,
    SUCTION_MIN_SEAL_COMPRESSION,
    SUCTION_REST_LENGTH,
    SpringContact,
    SuctionSpring,
)
from embodied_agent.simulator.world import (
    GRIP_RADIUS,
    RELEASE_POS_JITTER,
    RELEASE_YAW_JITTER,
    TABLE_SURFACE_Z,
    WORK_RADIUS,
    ReleaseResult,
    SimWorld,
)

__all__ = [
    "BLOCK_EDGE",
    "FLANGE_DOWN_QUATERNION",
    "GRIP_RADIUS",
    "RELEASE_POS_JITTER",
    "RELEASE_YAW_JITTER",
    "SLOT_COLORS",
    "SUCTION_MAX_COMPRESSION",
    "SUCTION_MIN_SEAL_COMPRESSION",
    "SUCTION_REST_LENGTH",
    "TABLE_SURFACE_Z",
    "TRAY_SLOT_HALF",
    "TRAY_SLOT_PITCH",
    "WORK_RADIUS",
    "Block",
    "BlockColor",
    "BlockState",
    "EmptyGripperError",
    "GripperBusyError",
    "ReleaseResult",
    "SimWorld",
    "SimulatorError",
    "SpringContact",
    "SpringOverCompressionError",
    "SuctionSpring",
    "TaskCard",
    "ToolHead",
    "Tray",
    "Workbench",
    "WorkRadiusExceededError",
    "default_world",
]
