"""仿真世界模型与坐标骨架（issue #403）+ 渲染器（#404）+ 仿真机械臂 TCP 服务（#405）+ 仿真视觉 TCP 服务（#406）+ 一键启动编排（#408）。

world/entities/spring/layout 为纯 Python、无 I/O、无 asyncio 的世界数据模型；
camera/renderer 用 numpy+cv2 出腕部相机图（针孔投影 + 平面着色 + 种子化噪声）；
robot_server 是 asyncio TCP 服务端（全真 AUBO 协议，真时长 + 真物理）；
vision_server 是 asyncio TCP 服务端（VmClient 兼容，CAPTURE 出真渲染图）；
runner 把共享同一 SimWorld 的三件套（机械臂/视觉 TCP + uvicorn Web 面板）一键拉起。
坐标约定严格遵守 docs/design/coordinate-system.md。
"""

from simulator.camera import (
    CAMERA_HEIGHT,
    CAMERA_HORIZONTAL_FOV_DEG,
    CAMERA_WIDTH,
    CameraView,
    VirtualCamera,
)
from simulator.entities import (
    BLOCK_EDGE,
    PLATE_HALF_X,
    PLATE_HALF_Y,
    PLATE_THICKNESS,
    SLOT_COLORS,
    TRAY_SLOT_HALF,
    TRAY_SLOT_PITCH,
    Block,
    BlockColor,
    BlockState,
    Plate,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
)
from simulator.errors import (
    EmptyGripperError,
    GripperBusyError,
    SimulatorError,
    SpringOverCompressionError,
    WorkRadiusExceededError,
)
from simulator.layout import default_world
from simulator.motion_executor import MotionExecutor, MotionOutcome
from simulator.mount import (
    MOUNT_CONFIG_PATH,
    CollisionLimits,
    ToolheadMount,
    load_collision_limits,
    load_toolhead_mount,
)
from simulator.renderer import (
    BLOCK_FACE_BGR,
    BLOCK_SIDE_BGR,
    PinholeRenderer,
    SceneRenderer,
    capture_filename,
)
from simulator.robot_server import SimRobotTcpServer, create_robot_server
from simulator.runner import SimEndpoints, run_sim
from simulator.spring import (
    FLANGE_DOWN_QUATERNION,
    SUCTION_MAX_COMPRESSION,
    SUCTION_MIN_SEAL_COMPRESSION,
    SUCTION_REST_LENGTH,
    SUCTION_TIP_DIAMETER,
    SUCTION_TIP_RADIUS,
    SuctionSpring,
)
from simulator.vision_server import (
    MAX_CAPTURE_IMAGES,
    SimVisionTcpServer,
    create_vision_server,
)
from simulator.world import (
    TABLE_SURFACE_Z,
    WORK_RADIUS,
    MotionCollision,
    ReleaseResult,
    SimWorld,
)

__all__ = [
    "BLOCK_EDGE",
    "BLOCK_FACE_BGR",
    "BLOCK_SIDE_BGR",
    "CAMERA_HEIGHT",
    "CAMERA_HORIZONTAL_FOV_DEG",
    "CAMERA_WIDTH",
    "CollisionLimits",
    "FLANGE_DOWN_QUATERNION",
    "MAX_CAPTURE_IMAGES",
    "MOUNT_CONFIG_PATH",
    "MotionCollision",
    "MotionExecutor",
    "MotionOutcome",
    "PLATE_HALF_X",
    "PLATE_HALF_Y",
    "PLATE_THICKNESS",
    "SLOT_COLORS",
    "SUCTION_MAX_COMPRESSION",
    "SUCTION_MIN_SEAL_COMPRESSION",
    "SUCTION_REST_LENGTH",
    "SUCTION_TIP_DIAMETER",
    "SUCTION_TIP_RADIUS",
    "TABLE_SURFACE_Z",
    "TRAY_SLOT_HALF",
    "TRAY_SLOT_PITCH",
    "WORK_RADIUS",
    "Block",
    "BlockColor",
    "BlockState",
    "CameraView",
    "EmptyGripperError",
    "GripperBusyError",
    "PinholeRenderer",
    "Plate",
    "ReleaseResult",
    "SceneRenderer",
    "SimEndpoints",
    "SimRobotTcpServer",
    "SimVisionTcpServer",
    "SimWorld",
    "SimulatorError",
    "SpringOverCompressionError",
    "SuctionSpring",
    "TaskCard",
    "ToolHead",
    "ToolheadMount",
    "Tray",
    "VirtualCamera",
    "Workbench",
    "WorkRadiusExceededError",
    "capture_filename",
    "create_robot_server",
    "create_vision_server",
    "default_world",
    "load_collision_limits",
    "load_toolhead_mount",
    "run_sim",
]
