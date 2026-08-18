"""渲染子包（issue #527）：腕部虚拟相机（camera）与服务端针孔软渲染器（renderer）。"""

from simulator.render.camera import (
    CAMERA_HEIGHT,
    CAMERA_HORIZONTAL_FOV_DEG,
    CAMERA_WIDTH,
    NEAR_PLANE_M,
    CameraView,
    VirtualCamera,
)
from simulator.render.renderer import (
    AMBIENT_LIGHT,
    BACKGROUND_BGR,
    BLOCK_FACE_BGR,
    BLOCK_SIDE_BGR,
    CARD_TEXTURE_H,
    CARD_TEXTURE_W,
    DIFFUSE_LIGHT,
    LIGHT_DIRECTION,
    NOISE_AMPLITUDE,
    TABLE_BGR,
    TRAY_BOARD_BGR,
    PinholeRenderer,
    SceneRenderer,
    capture_filename,
)

__all__ = [
    "AMBIENT_LIGHT",
    "BACKGROUND_BGR",
    "BLOCK_FACE_BGR",
    "BLOCK_SIDE_BGR",
    "CAMERA_HEIGHT",
    "CAMERA_HORIZONTAL_FOV_DEG",
    "CAMERA_WIDTH",
    "CARD_TEXTURE_H",
    "CARD_TEXTURE_W",
    "DIFFUSE_LIGHT",
    "LIGHT_DIRECTION",
    "NEAR_PLANE_M",
    "NOISE_AMPLITUDE",
    "TABLE_BGR",
    "TRAY_BOARD_BGR",
    "CameraView",
    "PinholeRenderer",
    "SceneRenderer",
    "VirtualCamera",
    "capture_filename",
]
