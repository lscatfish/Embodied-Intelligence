# SPDX-License-Identifier: Apache-2.0
"""全局相机模型测试工具（issue #590）：合成几何生成 + 模型发布 + 后端组装。

合成观测用 cv2.projectPoints 独立 oracle 生成（不复制生产投影代码），
供 vision / gui / simulator 各测试目录共用（跨目录经 sys.path.insert 导入）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from embodied_agent.camera.model import GlobalCameraModel, SweepTier  # noqa: E402
from embodied_agent.camera.store import CameraModelStore, PlaneArchives  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402

# 合成场景常数（与真机同量级：1280×960、60° 水平视场、D≈350~450mm、斜装俯视）
WIDTH, HEIGHT = 1280, 960
FOCAL = (WIDTH / 2.0) / math.tan(math.radians(30.0))
DIST_TRUE = np.array([-0.18, 0.06, 0.0008, -0.0006], dtype=np.float64)
OBS_XY = (0.30, -0.25)
OBS_Z = 0.60
ANCHOR_PLANE_PHYS = 0.20  # 锚定块顶面物理高度（米）
CUP_OFFSET = 0.16  # 法兰 → 杯尖竖直偏移（米，常数）
ANCHOR_TOUCH = ANCHOR_PLANE_PHYS + CUP_OFFSET
CAM_OFFSET = np.array([0.10, 0.05, 0.04])
FLANGE_QUAT = (0.05, 0.02, -0.71, 0.70)


def _world_to_camera_rotation() -> np.ndarray:
    view = np.array([0.15, -0.10, -1.0])
    view /= np.linalg.norm(view)
    x_axis = np.cross(view, np.array([0.0, 0.0, 1.0]))
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(view, x_axis)
    y_axis /= np.linalg.norm(y_axis)
    return np.vstack([x_axis, y_axis, view])


_R_WC = _world_to_camera_rotation()
_K = np.array([[FOCAL, 0, WIDTH / 2], [0, FOCAL, HEIGHT / 2], [0, 0, 1]], dtype=np.float64)


def project(
    points_world: np.ndarray, flange_xyz, *, distortion=None, roll_deg: float = 0.0, cam_offset=None
) -> np.ndarray:
    """世界点 → 畸变像素（cv2 独立 oracle）。flange 为 (x, y, z) 任意可迭代。

    distortion 缺省 = DIST_TRUE（强畸变真值）；可传零向量生成无畸变观测
    （可辨识性闸测试用，issue #670）。roll_deg = 相机绕光轴的安装转角
    （真机支架可 90°/180° 任意安装，issue #771），缺省 0 = 轴对齐。
    cam_offset = 相机光心相对法兰的偏移覆盖（缺省 CAM_OFFSET；issue #773
    档间尺度测试用它放大「光心 ≠ 法兰」高度差，复现真机的距离比误放大）。
    """
    dist = DIST_TRUE if distortion is None else distortion
    offset = CAM_OFFSET if cam_offset is None else np.asarray(cam_offset, dtype=np.float64)
    camera_center = np.asarray(flange_xyz, dtype=np.float64) + offset
    rotation = _R_WC
    if roll_deg:
        theta = math.radians(roll_deg)
        c, s = math.cos(theta), math.sin(theta)
        roll = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        rotation = roll @ _R_WC
    tvec = -rotation @ camera_center
    rvec, _ = cv2.Rodrigues(rotation)
    projected, _ = cv2.projectPoints(np.asarray(points_world, dtype=np.float64), rvec, tvec, _K, dist)
    return projected.reshape(-1, 2)


def flange_pose(x: float = OBS_XY[0], y: float = OBS_XY[1], z: float = OBS_Z) -> RobotPose:
    return RobotPose(x, y, z, *FLANGE_QUAT)


def synthetic_tiers(raises=(0.0, 0.05, 0.10), base_step: float = 0.15, distortion=None) -> list[SweepTier]:
    """合成多档扫点观测（锚定块位于画面中心附近，步距按距离比例放大）。

    distortion 透传给投影 oracle（缺省 = 强畸变真值；零向量生成无畸变观测，
    供 solve_distortion=False 的零畸变模型标定/解算链路测试用）。
    """
    block_xy = (OBS_XY[0] + 0.166, OBS_XY[1] + 0.006)  # 光轴落点附近
    block_world = np.array([[*block_xy, ANCHOR_PLANE_PHYS]])
    tiers = []
    for raise_m in raises:
        tier_z = OBS_Z + raise_m
        dist = tier_z - ANCHOR_PLANE_PHYS
        step = base_step * dist / (OBS_Z - ANCHOR_PLANE_PHYS)
        pairs = []
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                flange = np.array([OBS_XY[0] + i * step, OBS_XY[1] + j * step, tier_z])
                pixel = project(block_world, flange, distortion=distortion)[0]
                world_mm = (
                    (block_xy[0] + OBS_XY[0] - flange[0]) * 1000.0,
                    (block_xy[1] + OBS_XY[1] - flange[1]) * 1000.0,
                )
                pairs.append(((float(pixel[0]), float(pixel[1])), world_mm))
        tiers.append(SweepTier(flange_z=tier_z, point_pairs=tuple(pairs)))
    return tiers


def synthetic_model(raises=(0.0, 0.05, 0.10)) -> GlobalCameraModel:
    """标定出合成场景的全局相机模型（干净数据，几何精确恢复）。"""
    return GlobalCameraModel.calibrate(
        synthetic_tiers(raises),
        reference_pose=flange_pose(),
        anchor_touch_z=ANCHOR_TOUCH,
        focal_px=FOCAL,
        image_size=(WIDTH, HEIGHT),
    )


# 合成场景托盘厚度（盘面−台面，米）：层判别场景依赖盘面明显高于台面（SOURCE 与
# SUPPORT 层高差），取与旧口径档相同的 0.24 保持相对几何
TRAY_THICKNESS = 0.05


def publish_synthetic_model(
    store: CameraModelStore,
    *,
    slot_floor_touch_z: float = ANCHOR_TOUCH - 0.03 + TRAY_THICKNESS,
    table_touch_z: float = ANCHOR_TOUCH - 0.03,
) -> PlaneArchives:
    """向 store 发布合成模型与平面存档，返回存档值。

    锚定台面口径（2026-09-25）：块高 = anchor − 台面 = 30mm；盘面 = 台面 + 槽高。
    """
    archives = PlaneArchives(
        slot_floor_touch_z=float(slot_floor_touch_z),
        table_touch_z=float(table_touch_z),
    )
    store.publish(synthetic_model(), plane_archives=archives)
    return archives


def build_backend(
    tmp_path,
    *,
    image_dir=None,
    slot_floor_touch_z=ANCHOR_TOUCH - 0.03 + TRAY_THICKNESS,
    table_touch_z=ANCHOR_TOUCH - 0.03,
    color_profiles=None,
    frame_source=None,
):
    """组装带合成模型的 store + OpenCV 后端（视觉/校核测试共用）。

    返回 (store, backend, archives)。color_profiles 未注入时用默认
    ColorProfileStore（生产目录，可能命中真实颜色档案）——走真实检测链路
    的测试必须显式注入隔离的 ColorProfileStore(base_dir=tmp_path)。
    frame_source 透传构造注入（脚本采图 fake，issue #1813 表面检测测试）。
    """
    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    archives = publish_synthetic_model(store, slot_floor_touch_z=slot_floor_touch_z, table_touch_z=table_touch_z)
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=image_dir or "./data/images",
        color_profiles=color_profiles,
        frame_source=frame_source,
    )
    return store, backend, archives


def mask_area_px(corners_px) -> float:
    """掩码像素面积（与生产 detector 的 cv2.contourArea 同语义）。

    估高（#639 面积口径）消费的是像素面积而非世界 mm²；合成检测与
    解算测试共用此唯一实现。
    """
    return float(cv2.contourArea(np.asarray(corners_px, dtype=np.float32).reshape(-1, 1, 2)))


class ScriptedFrameSource:
    """脚本采图 fake（共享替身）：按脚本逐帧写图返回路径；on_capture 钩子供中途换版注入。

    只伪造采图 I/O（FrameSource 契约），帧内容由调用方用投影 oracle 合成——
    检测/解算链路全生产（L1 纪律）。原属 test_surface_detection.py（#1813），
    随复检视差测试（2026-09-25 红块事故）第二消费方收敛至此。
    """

    backend_name = "scripted"

    def __init__(self, images: list, tmp_path: Path, on_capture=None):
        self._images = list(images)
        self._dir = tmp_path
        self._on_capture = on_capture
        self.captures = 0

    @property
    def is_connected(self) -> bool:
        return True

    async def capture(self) -> str:
        index = min(self.captures, len(self._images) - 1)
        self.captures += 1
        if self._on_capture is not None:
            self._on_capture()
        path = self._dir / f"00_scripted_{index:03d}.jpeg"
        cv2.imwrite(str(path), self._images[index])
        return str(path)

    async def probe(self) -> bool:
        return True

    def set_image_dir(self, image_dir: str) -> None:
        pass

    async def close(self) -> None:
        pass


def consistent_detection(
    world_xy,
    *,
    plane_touch_z: float = ANCHOR_TOUCH - 0.03,
    pose: RobotPose | None = None,
    size_mm: float = 30.0,
    angle_deg: float = 0.0,
    distortion=None,
    roll_deg: float = 0.0,
    cam_offset=None,
):
    """生成与合成模型自洽的像素检测 dict（30mm 方块经投影 oracle 落到像素）。

    world_xy 为方块中心世界坐标（米）；检测 dict 与生产 DetectionService 输出同构。
    distortion 透传给投影 oracle（缺省 = 强畸变真值；零向量生成无畸变观测，issue #670）。
    roll_deg 透传相机安装转角（issue #771）；cam_offset 透传光心偏移覆盖（issue #773）。
    """
    pose = pose or flange_pose()
    plane_phys = plane_touch_z - CUP_OFFSET
    theta = math.radians(angle_deg)
    half = size_mm / 2000.0
    local = np.array([[-half, -half], [half, -half], [half, half], [-half, half]])
    rot = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
    corners_world = np.array([[*world_xy, plane_phys]]) + np.column_stack([local @ rot.T, np.full(4, 0.0)])
    pixels = project(
        corners_world, (pose.x, pose.y, pose.z), distortion=distortion, roll_deg=roll_deg, cam_offset=cam_offset
    )
    corners_px = [(float(p[0]), float(p[1])) for p in pixels]
    center = pixels.mean(axis=0)
    return {
        "center_u": float(center[0]),
        "center_v": float(center[1]),
        "corners_px": corners_px,
        "angle_deg": angle_deg,
        "area": mask_area_px(corners_px),
    }
