"""仿真世界模型与坐标骨架（issue #403）+ 渲染器（#404）+ 仿真机械臂 TCP 服务（#405）+ 仿真视觉 TCP 服务（#406）+ 一键启动编排（#408）。

world/entities/spring/layout 为纯 Python、无 I/O、无 asyncio 的世界数据模型；
camera/renderer 用 numpy+cv2 出腕部相机图（针孔投影 + 平面着色 + 种子化噪声）；
robot_server 是 asyncio TCP 服务端（全真 AUBO 协议，真时长 + 真物理）；
vision_server 是 asyncio TCP 服务端（VmClient 兼容，CAPTURE 出真渲染图）；
runner 把共享同一 SimWorld 的三件套（机械臂/视觉 TCP + uvicorn Web 面板）一键拉起。
坐标约定严格遵守 docs/design/coordinate-system.md。
顶层按领域子包组织（issue #527）；本门面为兼容层，re-export 逐步消除（issue #530）。
"""

# 环安全序：world 必须先于 config 导入——config.mount 模块级引用
# world.errors/world.spring（触发 world 包初始化），而 world.entities 引用
# config.mount.CAMERA_DX_DEFAULT；config 在前会在其 mount 半初始化时回灌
# 世界包，造成循环导入（issue #527 子包化新增环，故保留此处非字母序）。
from simulator.world import (  # isort: skip
    BLOCK_EDGE,
    FLANGE_DOWN_QUATERNION,
    PLATE_HALF_X,
    PLATE_HALF_Y,
    PLATE_THICKNESS,
    SLOT_COLORS,
    SUCTION_MAX_COMPRESSION,
    SUCTION_REST_LENGTH,
    SUCTION_TIP_DIAMETER,
    SUCTION_TIP_RADIUS,
    TABLE_SURFACE_Z,
    TRAY_SLOT_HALF,
    TRAY_SLOT_PITCH,
    WORK_RADIUS,
    Block,
    BlockColor,
    BlockState,
    MotionCollision,
    Plate,
    ReleaseResult,
    SimulatorError,
    SimWorld,
    SpringOverCompressionError,
    SuctionSpring,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
    WorkRadiusExceededError,
    default_world,
)

from simulator.config import (
    MOUNT_CONFIG_PATH,
    CollisionLimits,
    ToolheadMount,
    load_collision_limits,
    load_toolhead_mount,
)
from simulator.motion import MotionExecutor, MotionOutcome
from simulator.net import (
    MAX_CAPTURE_IMAGES,
    SimRobotTcpServer,
    SimVisionTcpServer,
    create_robot_server,
    create_vision_server,
)
from simulator.render import (
    BLOCK_FACE_BGR,
    BLOCK_SIDE_BGR,
    CAMERA_HEIGHT,
    CAMERA_HORIZONTAL_FOV_DEG,
    CAMERA_WIDTH,
    CameraView,
    PinholeRenderer,
    SceneRenderer,
    VirtualCamera,
    capture_filename,
)
from simulator.runner import SimEndpoints, run_sim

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
