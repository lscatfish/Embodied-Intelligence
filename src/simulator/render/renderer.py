"""服务端针孔透视渲染器（issue #404）。

numpy+cv2 自写软渲染：面片角点针孔投影 + 近裁剪面逐角裁剪
（Sutherland–Hodgman，凸面片裁剪后仍为凸多边形，issue #499）+
逐像素深度缓冲遮挡判定（面片平面 1/z 在图像坐标仿射，bbox mask 填充 +
深度测试，与绘制顺序无关，issue #494）+ fillConvexPoly / warpPerspective 贴图，
背面剔除，侧面平面着色（法线·固定光方向），种子化 ±2 像素强度噪声
（随机源来自传入的 random.Random 或 seed 参数，不碰全局）。
输出 BGR np.ndarray / JPEG 字节流；照片命名遵循真机 00_YYYYMMDDhhmmssXXXX.jpeg。

渲染入口 SceneRenderer 为抽象基类：后续 WebGL 出图（与软渲染结果混合的模式）
实现同一接口即可替换；render_jpeg 默认 render 后 cv2 编码，直接出 JPEG 的管线可整体覆盖。

颜色设计：方块/托盘槽六色选 HSV 可检的纯色（对准 vision/opencv/detector.py
DEFAULT_THRESHOLDS 各色域中段），台面为中性低饱和灰（S=0，防 HSV 误检）。
"""

from __future__ import annotations

import math
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

import cv2
import numpy as np

from robot_protocol.pose import quaternion_to_rotation_matrix
from simulator.render.camera import VirtualCamera
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y, CARD_Z, BlockColor
from simulator.world.errors import SimulatorError
from simulator.world.world import TABLE_HALF_EXTENT, TABLE_SURFACE_Z, SimWorld

# 六色方块/槽色块的 BGR 纯色（对准检测管线各色域中段，HSV 必检出）
BLOCK_FACE_BGR: dict[BlockColor, tuple[int, int, int]] = {
    BlockColor.RED: (0, 42, 255),  # H=5
    BlockColor.ORANGE: (0, 144, 255),  # H=17
    BlockColor.YELLOW: (0, 255, 255),  # H=30
    BlockColor.GREEN: (0, 255, 0),  # H=60
    BlockColor.BLUE: (255, 85, 0),  # H=110
    BlockColor.PURPLE: (255, 0, 255),  # H=150
}
# 方块侧面色（其余五面，issue #503）：中灰（RGB≈128 档低饱和灰，S=0 不入六色色域，
# 防 HSV 误检）；取稍深于台面灰 (128,128,128) 以区分方块与台面，保留平面着光明暗给
# 侧面立体感（_shade 对纯灰各通道等比缩放，S 恒为 0）。
BLOCK_SIDE_BGR = (100, 100, 100)
# 台面：中性低饱和灰（S=0，任何色域都不检出）
TABLE_BGR = (128, 128, 128)
# 台面以外的背景（画面边缘）：更深的灰
BACKGROUND_BGR = (70, 70, 70)
# 托盘板：暖灰（S≈42，低于全部色域 S 下限）
TRAY_BOARD_BGR = (100, 110, 120)

# 台面半边长（米）：工作台渲染范围与隐形围栏边界的单一来源，定义在 world/world.py
# （renderer 依赖 world 而非反向，见 world/world.py 的 TABLE_HALF_EXTENT docstring）
# 托盘板几何（半宽/厚度）单一数据源在实体定义 Plate（world/entities.py）；本模块不再
# 复制 TRAY_BOARD_HALF_X/HALF_Y/THICKNESS 常量（ADR 0019 决策 9，渲染层常量退役）。
# 任务卡几何常量 CARD_HALF_X/Y、CARD_Z 已随实体下沉 world/entities.py（同一模式）。
# 任务卡贴图分辨率（px），4:3 与卡几何一致
CARD_TEXTURE_W = 240
CARD_TEXTURE_H = 180

# 平面着色：固定光方向（基坐标系，已归一化），强度 = AMBIENT + DIFFUSE·max(0, n·L)
_LIGHT_RAW = (-0.4, -0.6, 1.0)
_LIGHT_NORM = math.sqrt(sum(v * v for v in _LIGHT_RAW))
LIGHT_DIRECTION = tuple(v / _LIGHT_NORM for v in _LIGHT_RAW)
AMBIENT_LIGHT = 0.55
DIFFUSE_LIGHT = 0.45

# 种子化像素强度噪声幅度：每通道 ±NOISE_AMPLITUDE
NOISE_AMPLITUDE = 2

# JPEG 编码参数（与真机 .jpeg 出图一致）
_JPEG_ENCODE_PARAMS = (cv2.IMWRITE_JPEG_QUALITY, 95)


def capture_filename(now: datetime | None = None) -> str:
    """真机同款照片命名 00_YYYYMMDDhhmmssXXXX.jpeg（XXXX = 微秒高 4 位）。

    src/ 侧唯一实现（tools/vm_smoke_server 的同名逻辑在 tools/，src/ 禁止 import），
    供后续视觉 TCP ticket 存图复用。
    """
    now = now or datetime.now()
    return f"00_{now:%Y%m%d%H%M%S}{now.microsecond // 100:04d}.jpeg"


class SceneRenderer(ABC):
    """渲染入口抽象（预留 WebGL 出图替换/混合模式）。

    实现约定：render 返回 BGR uint8 np.ndarray；render_jpeg 默认 render 后 cv2 编码，
    子类（如直接出 JPEG 的 WebGL 管线）可整体覆盖 render_jpeg。
    """

    @abstractmethod
    def render(self, world: SimWorld) -> np.ndarray:
        """渲染当前世界一帧，返回 BGR uint8 图像。"""

    def render_jpeg(self, world: SimWorld) -> bytes:
        """渲染并编码为 JPEG 字节流。"""
        ok, buffer = cv2.imencode(".jpg", self.render(world), list(_JPEG_ENCODE_PARAMS))
        if not ok:
            raise SimulatorError("JPEG 编码失败")
        return bytes(buffer)


@dataclass
class _Face:
    """一个待绘面片：基坐标系角点（右手定则序，外法线）+ 颜色/贴图。"""

    corners: list[tuple[float, float, float]]
    color_bgr: tuple[int, int, int]
    flat_shading: bool  # True=侧面：平面着色；False=顶面/贴面：原色
    texture: np.ndarray | None = None  # 任务卡贴图（BGR）；非 None 时走 warpPerspective

    @property
    def normal(self) -> tuple[float, float, float]:
        """外法线（由前三个角点叉积，依赖角点右手定则序）。"""
        ax, ay, az = (self.corners[1][i] - self.corners[0][i] for i in range(3))
        bx, by, bz = (self.corners[2][i] - self.corners[1][i] for i in range(3))
        nx, ny, nz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
        norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        return (nx / norm, ny / norm, nz / norm)


def _clip_to_near_plane(
    cam_points: list[tuple[float, float, float]],
    near: float,
    attrs: list[tuple[float, float]] | None = None,
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float]] | None]:
    """Sutherland–Hodgman 逐角裁剪：相机系凸多边形对近裁剪面 z ≥ near 求交。

    「任一角点过近整面剔除」会把横跨近裁剪面的大面片（台面 ±0.6m）整张抹掉——
    大角度姿态下台面近端角点落到近裁剪面之后，工作台渲染整张丢失（issue #499）；
    逐角裁剪只裁去近裁剪面之后的部分，凸面片裁剪后仍为凸多边形（3~5 角）。
    attrs（贴图纹理坐标）随角点同分割比插值——多边形边在相机系与贴图源上
    同为直线（局部系→相机系为仿射映射），交点分割比一致。
    """
    clipped: list[tuple[float, float, float]] = []
    clipped_attrs: list[tuple[float, float]] | None = [] if attrs is not None else None
    for i, current in enumerate(cam_points):
        previous = cam_points[i - 1]
        inside_current = current[2] >= near
        inside_previous = previous[2] >= near
        if inside_current != inside_previous:
            t = (near - previous[2]) / (current[2] - previous[2])
            clipped.append(
                (
                    previous[0] + t * (current[0] - previous[0]),
                    previous[1] + t * (current[1] - previous[1]),
                    near,
                )
            )
            if attrs is not None and clipped_attrs is not None:
                prev_a, curr_a = attrs[i - 1], attrs[i]
                clipped_attrs.append((prev_a[0] + t * (curr_a[0] - prev_a[0]), prev_a[1] + t * (curr_a[1] - prev_a[1])))
        if inside_current:
            clipped.append(current)
            if attrs is not None and clipped_attrs is not None:
                clipped_attrs.append(attrs[i])
    return clipped, clipped_attrs


def _homography_from_points(src: list[tuple[float, float]], dst: list[tuple[float, float]]) -> np.ndarray:
    """超定点对应（>4 点，近裁剪裁掉一角后的五角）解单应：DLT + SVD 零空间。

    面片共面约束下方程组相容，解与四角精确单应一致。
    """
    rows = []
    for (x, y), (u, v) in zip(src, dst, strict=True):
        rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y, -u])
        rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y, -v])
    _, _, vt = np.linalg.svd(np.asarray(rows, dtype=np.float64))
    return vt[-1].reshape(3, 3)


def _yaw_quad(
    cx: float, cy: float, half_x: float, half_y: float, yaw: float, z: float
) -> list[tuple[float, float, float]]:
    """水平四边形角点（基坐标系）：局部 (±half_x, ±half_y) 经 yaw 旋转 + 平移，法线 +Z。"""
    c, s = math.cos(yaw), math.sin(yaw)
    return [
        (cx + c * lx - s * ly, cy + s * lx + c * ly, z)
        for lx, ly in ((-half_x, -half_y), (half_x, -half_y), (half_x, half_y), (-half_x, half_y))
    ]


def _box_faces(
    cx: float, cy: float, half_x: float, half_y: float, yaw: float, z0: float, z1: float
) -> list[tuple[list[tuple[float, float, float]], bool]]:
    """长方体面片：[(角点, 是否顶面)]。顶面法线 +Z，侧面外法线（角点右手定则序）。"""
    c, s = math.cos(yaw), math.sin(yaw)

    def rot(lx: float, ly: float, z: float) -> tuple[float, float, float]:
        return (cx + c * lx - s * ly, cy + s * lx + c * ly, z)

    local = [(-half_x, -half_y), (half_x, -half_y), (half_x, half_y), (-half_x, half_y)]
    top = [rot(lx, ly, z1) for lx, ly in local]
    faces: list[tuple[list[tuple[float, float, float]], bool]] = [(top, True)]
    for i in range(4):
        j = (i + 1) % 4
        # 边 i→j（俯视逆时针多边形），外法线朝外的角点序：j顶, i顶, i底, j底
        side = [rot(*local[j], z1), rot(*local[i], z1), rot(*local[i], z0), rot(*local[j], z0)]
        faces.append((side, False))
    return faces


def _box_faces_3d(
    center: tuple[float, float, float],
    halfs: tuple[float, float, float],
    rot: np.ndarray,
) -> list[tuple[list[tuple[float, float, float]], bool]]:
    """任意姿态长方体面片：[(角点, 是否彩色面)]，角点基坐标系、外法线右手定则序。

    rot 为 3×3 旋转矩阵（基系向量 = rot @ 局部系向量，quaternion_to_rotation_matrix）。
    六面角点序满足 (切向1 × 切向2) = 外法向，保证 _Face.normal 得到朝外法线。
    彩色面（issue #503）绑定**方块局部 +Z 物理面**（出厂顶面，faces_local 中局部
    法向 (0,0,1) 的那一面），不再跟随世界朝向——方块被碰翻后彩色面随体转向、朝上的
    面呈灰（由调用方以 BLOCK_SIDE_BGR 着色）；彩色面原色不平面着色，其余五面中灰 +
    平面着色。方块等引擎刚体的真实 3D 位姿（含翻倒）由此绘制（ADR 0019）。
    """
    hx, hy, hz = halfs
    half_by_axis = (hx, hy, hz)
    cx, cy, cz = center
    # 六面 (局部法向, 切向1, 切向2)：t1×t2 = n 使角点序为外法线右手定则序；
    # 角点沿 t1/t2 方向的偏移各乘该轴半边长
    faces_local = [
        ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
        ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
        ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
    ]

    def axis_half(axis: tuple[float, float, float]) -> float:
        """单位轴向量的对应半边长（t1/t2 均为坐标轴单位向量）。"""
        return half_by_axis[0] * abs(axis[0]) + half_by_axis[1] * abs(axis[1]) + half_by_axis[2] * abs(axis[2])

    # 彩色面 = 局部法向 (0,0,1) 的物理面（出厂顶面），唯一确定，与姿态无关
    top_index = next(i for i, (normal, _, _) in enumerate(faces_local) if normal == (0.0, 0.0, 1.0))

    faces: list[tuple[list[tuple[float, float, float]], bool]] = []
    for index, (normal, t1, t2) in enumerate(faces_local):
        nh = axis_half(normal)
        h1 = axis_half(t1)
        h2 = axis_half(t2)
        corners = []
        for s1, s2 in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
            local = (
                normal[0] * nh + t1[0] * s1 * h1 + t2[0] * s2 * h2,
                normal[1] * nh + t1[1] * s1 * h1 + t2[1] * s2 * h2,
                normal[2] * nh + t1[2] * s1 * h1 + t2[2] * s2 * h2,
            )
            corners.append(
                (
                    cx + rot[0, 0] * local[0] + rot[0, 1] * local[1] + rot[0, 2] * local[2],
                    cy + rot[1, 0] * local[0] + rot[1, 1] * local[1] + rot[1, 2] * local[2],
                    cz + rot[2, 0] * local[0] + rot[2, 1] * local[1] + rot[2, 2] * local[2],
                )
            )
        faces.append((corners, index == top_index))
    return faces


def _placeholder_card_image(slot_index: int) -> np.ndarray:
    """空任务卡的占位贴图：白底黑框 + "TASK {slot_index}" 文字。"""
    image = np.full((CARD_TEXTURE_H, CARD_TEXTURE_W, 3), 245, dtype=np.uint8)
    cv2.rectangle(image, (2, 2), (CARD_TEXTURE_W - 3, CARD_TEXTURE_H - 3), (0, 0, 0), 2)
    text = f"TASK {slot_index}"
    (text_w, text_h), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.2, 2)
    origin = ((CARD_TEXTURE_W - text_w) // 2, (CARD_TEXTURE_H + text_h) // 2)
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2, cv2.LINE_AA)
    return image


class PinholeRenderer(SceneRenderer):
    """针孔软渲染器（逐像素深度缓冲 + 平面着色 + 种子化噪声）。

    seed / rng 二选一，都不传为真随机；随机源只用于像素强度噪声，不碰全局。
    同世界同种子的两个实例逐字节一致；同一实例连续渲染噪声逐帧推进（确定性序列）。
    """

    def __init__(
        self,
        camera: VirtualCamera | None = None,
        *,
        seed: int | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if rng is not None and seed is not None:
            raise ValueError("seed 与 rng 二选一，不能同时传")
        self.camera = camera or VirtualCamera()
        self._rng = rng if rng is not None else random.Random(seed)

    def render(self, world: SimWorld) -> np.ndarray:
        view = self.camera.view_from_toolhead(world.toolhead)
        image = np.full((self.camera.height, self.camera.width, 3), BACKGROUND_BGR, dtype=np.uint8)
        # 逐像素深度缓冲：遮挡关系按像素深度判定，与面片绘制顺序无关。
        # 旧画家算法按面片平均深度排序，相机偏转后大面片（台面/板）深度范围与
        # 小面片交织导致错序涂盖（issue #494）；深度缓冲彻底消除该类缺陷。
        depth_buffer = np.full((self.camera.height, self.camera.width), np.inf, dtype=np.float64)
        for face in self._collect_faces(world):
            cam_points = [self.camera.to_camera(view, corner) for corner in face.corners]
            texture_src = None
            if face.texture is not None:
                tex_h, tex_w = face.texture.shape[:2]
                # src 顶点顺序垂直翻转：纹理顶部（数组第 0 行）映射到基系 +Y 侧角点
                # （图像上方），否则贴图上下颠倒（issue #441，详见 _warp_texture_bbox）
                texture_src = [(0.0, tex_h), (tex_w, tex_h), (tex_w, 0.0), (0.0, 0.0)]
            cam_points, texture_src = _clip_to_near_plane(cam_points, self.camera.near_plane, texture_src)
            if len(cam_points) < 3:
                continue  # 整面位于近裁剪面之后
            centroid = tuple(sum(p[i] for p in face.corners) / len(face.corners) for i in range(3))
            to_camera = tuple(view.center[i] - centroid[i] for i in range(3))
            normal = face.normal
            if sum(normal[i] * to_camera[i] for i in range(3)) <= 0.0:
                continue  # 背面剔除
            # uvs 与 VirtualCamera.project_camera 同源（投影数学单一来源，issue #504）：
            # 渲染随相机畸变参数走；默认零畸变与旧线性公式数学等价
            uvs = [self.camera.project_camera(x, y, z) for x, y, z in cam_points]
            self._draw_face(image, depth_buffer, uvs, cam_points, face, texture_src)
        return self._apply_noise(image)

    def _draw_face(
        self,
        image: np.ndarray,
        depth_buffer: np.ndarray,
        uvs: list[tuple[float, float]],
        cam_points: list[tuple[float, float, float]],
        face: _Face,
        texture_src: list[tuple[float, float]] | None,
    ) -> None:
        """单面片光栅化：bbox 内 mask 填充 + 透视校正深度测试，更近者写入图像与深度缓冲。"""
        us = [u for u, _ in uvs]
        vs = [v for _, v in uvs]
        u0 = max(int(math.floor(min(us))), 0)
        u1 = min(int(math.ceil(max(us))), self.camera.width - 1)
        v0 = max(int(math.floor(min(vs))), 0)
        v1 = min(int(math.ceil(max(vs))), self.camera.height - 1)
        if u0 > u1 or v0 > v1:
            return
        mask = np.zeros((v1 - v0 + 1, u1 - u0 + 1), dtype=np.uint8)
        points = np.round(np.asarray([(u - u0, v - v0) for u, v in uvs], dtype=np.float64)).astype(np.int32)
        cv2.fillConvexPoly(mask, points.reshape(-1, 1, 2), 1)
        if not mask.any():
            return
        z_map = self._face_depth_map(uvs, cam_points, u0, u1, v0, v1)
        region = depth_buffer[v0 : v1 + 1, u0 : u1 + 1]
        write = mask.astype(bool) & (z_map < region)
        if face.texture is not None:
            texture_pixels, warped_mask = self._warp_texture_bbox(face.texture, texture_src, uvs, u0, u1, v0, v1)
            write &= warped_mask
        if not write.any():
            return
        color_region = texture_pixels if face.texture is not None else self._shade(face)
        image[v0 : v1 + 1, u0 : u1 + 1][write] = color_region[write] if face.texture is not None else color_region
        region[write] = z_map[write]

    @staticmethod
    def _face_depth_map(
        uvs: list[tuple[float, float]],
        cam_points: list[tuple[float, float, float]],
        u0: int,
        u1: int,
        v0: int,
        v1: int,
    ) -> np.ndarray:
        """面片逐像素深度（相机系 z）：平面点 1/z 在图像坐标 (u, v) 上严格仿射，
        由（近裁剪裁剪后的）角点最小二乘解出系数（平面约束下为精确解）后按像素求值。
        畸变非零时 1/z 在畸变像素坐标上不再严格仿射，最小二乘解为近似（畸变量级
        像素级，遮挡判定误差可忽略）。"""
        design = np.array([[u, v, 1.0] for u, v in uvs], dtype=np.float64)
        inv_z = np.array([1.0 / z for _, _, z in cam_points], dtype=np.float64)
        coef, _, _, _ = np.linalg.lstsq(design, inv_z, rcond=None)
        vv, uu = np.mgrid[v0 : v1 + 1, u0 : u1 + 1]
        return 1.0 / (coef[0] * uu + coef[1] * vv + coef[2])

    def _warp_texture_bbox(
        self,
        texture: np.ndarray,
        src: list[tuple[float, float]] | None,
        uvs: list[tuple[float, float]],
        u0: int,
        u1: int,
        v0: int,
        v1: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        """贴图源点 → 投影角点 warp，返回 bbox 区域的 BGR 像素与覆盖 mask。

        法兰朝下时相机图 v 增 = 基系 -Y（render/camera.py 图像坐标约定），而 _yaw_quad 角点
        0/1 在基系 -Y 侧（图像下方）；src 顶点顺序须垂直翻转，让纹理顶部（数组第 0 行）
        映射到基系 +Y 侧角点（图像上方），否则贴图上下颠倒（issue #441）。
        src/uvs 为近裁剪裁剪后的角点（issue #499）：四角走精确单应；五角（裁掉
        一角）SVD 解超定单应（面片共面，方程组相容）；三角（裁剪后仅剩一隅的
        细条）仿射近似（细条区域内透视与仿射差异亚像素级）。
        畸变非零时纹理→图像的真实映射非单应（径向畸变为非线性 warp），此处为
        与深度缓冲同级的角点级单应近似，畸变量级像素级、默认 0 无影响（对齐
        _face_depth_map 畸变注释的先例）。
        覆盖 mask 由同变换 warp 全 1 图得出（BORDER_CONSTANT 0），标出实际写入像素。
        """
        assert src is not None and len(src) == len(uvs)
        src_arr = np.array(src, dtype=np.float32)
        dst_arr = np.array(uvs, dtype=np.float32)
        if len(src) == 3:
            warp = cv2.warpAffine
            matrix = cv2.getAffineTransform(src_arr, dst_arr)
        elif len(src) == 4:
            warp = cv2.warpPerspective
            matrix = cv2.getPerspectiveTransform(src_arr, dst_arr)
        else:
            warp = cv2.warpPerspective
            matrix = _homography_from_points(src, uvs)
        tex_h, tex_w = texture.shape[:2]
        size = (self.camera.width, self.camera.height)
        canvas = np.zeros((self.camera.height, self.camera.width, 3), dtype=np.uint8)
        warp(texture, matrix, size, dst=canvas, borderMode=cv2.BORDER_TRANSPARENT)
        coverage = np.zeros((self.camera.height, self.camera.width), dtype=np.float32)
        warp(np.ones((tex_h, tex_w), dtype=np.float32), matrix, size, dst=coverage, borderMode=cv2.BORDER_CONSTANT)
        box = (slice(v0, v1 + 1), slice(u0, u1 + 1))
        return canvas[box], coverage[box] > 0.5

    # ---------- 场景面片 ----------

    def _collect_faces(self, world: SimWorld) -> list[_Face]:
        faces: list[_Face] = []
        wb = world.workbench
        # 台面
        faces.append(
            _Face(
                corners=_yaw_quad(wb.x, wb.y, TABLE_HALF_EXTENT, TABLE_HALF_EXTENT, wb.yaw, TABLE_SURFACE_Z),
                color_bgr=TABLE_BGR,
                flat_shading=False,
            )
        )
        # 托盘板（盒体）+ 六槽色块：板几何单一数据源在实体定义 Plate
        tray = world.tray
        plate = tray.plate
        tray_cx, tray_cy = world.table_to_base(tray.x, tray.y)
        tray_yaw = world.table_yaw_to_base(tray.yaw)
        for corners, is_top in _box_faces(
            tray_cx, tray_cy, plate.half_x, plate.half_y, tray_yaw, TABLE_SURFACE_Z, plate.thickness
        ):
            faces.append(_Face(corners=corners, color_bgr=TRAY_BOARD_BGR, flat_shading=not is_top))
        for color, (sx, sy) in tray.slot_centers().items():
            slot_cx, slot_cy = world.table_to_base(sx, sy)
            faces.append(
                _Face(
                    corners=_yaw_quad(
                        slot_cx, slot_cy, tray.slot_half, tray.slot_half, tray_yaw, plate.thickness + 0.0005
                    ),
                    color_bgr=BLOCK_FACE_BGR[color],
                    flat_shading=False,
                )
            )
        # 任务卡（贴图面片）
        for card in world.task_cards:
            card_cx, card_cy = world.table_to_base(card.x, card.y)
            faces.append(
                _Face(
                    corners=_yaw_quad(
                        card_cx, card_cy, CARD_HALF_X, CARD_HALF_Y, world.table_yaw_to_base(card.yaw), CARD_Z
                    ),
                    color_bgr=(245, 245, 245),
                    flat_shading=False,
                    texture=self._card_texture(card.image, card.slot_index),
                )
            )
        # 方块（引擎刚体真实 3D 位姿：直立/落槽/翻倒/被吸起一律从引擎读，ADR 0019）
        # 彩色面（issue #503）：颜色绑定方块局部 +Z 物理面（出厂顶面），随体转向；
        # 其余五面统一中灰（BLOCK_SIDE_BGR，S=0 不入检测色域），保留平面着光明暗。
        for block in world.blocks:
            pose = world.block_pose(block)
            half = block.edge / 2.0
            rot = quaternion_to_rotation_matrix(pose.qw, pose.qx, pose.qy, pose.qz)
            for corners, is_colored in _box_faces_3d((pose.x, pose.y, pose.z), (half, half, half), rot):
                color_bgr = BLOCK_FACE_BGR[block.color] if is_colored else BLOCK_SIDE_BGR
                faces.append(_Face(corners=corners, color_bgr=color_bgr, flat_shading=not is_colored))
        return faces

    @staticmethod
    def _card_texture(image_ref: str | bytes, slot_index: int) -> np.ndarray:
        """任务卡贴图：路径/字节解码为 BGR 图；空引用画占位卡。读图失败直接抛错，不兜底。"""
        if isinstance(image_ref, bytes) and image_ref:
            decoded = cv2.imdecode(np.frombuffer(image_ref, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is None:
                raise ValueError(f"任务卡 {slot_index} 图片字节无法解码")
            return decoded
        if isinstance(image_ref, str) and image_ref:
            decoded = cv2.imread(image_ref)
            if decoded is None:
                raise FileNotFoundError(f"任务卡 {slot_index} 图片无法读取: {image_ref}")
            return decoded
        return _placeholder_card_image(slot_index)

    # ---------- 绘制 ----------

    @staticmethod
    def _shade(face: _Face) -> tuple[int, int, int]:
        """侧面平面着色：强度 = AMBIENT + DIFFUSE·max(0, n·L)；顶面原色。"""
        if not face.flat_shading:
            return face.color_bgr
        normal = face.normal
        factor = AMBIENT_LIGHT + DIFFUSE_LIGHT * max(0.0, sum(normal[i] * LIGHT_DIRECTION[i] for i in range(3)))
        return tuple(int(round(channel * factor)) for channel in face.color_bgr)

    def _apply_noise(self, image: np.ndarray) -> np.ndarray:
        """种子化像素强度噪声（每通道 ±NOISE_AMPLITUDE）：随机源取自本实例 random.Random
        （getrandbits 派生 numpy 子种子），确定性可复现，不碰全局随机源。"""
        generator = np.random.default_rng(self._rng.getrandbits(64))
        noise = generator.integers(-NOISE_AMPLITUDE, NOISE_AMPLITUDE + 1, size=image.shape, dtype=np.int16)
        return np.clip(image.astype(np.int16) + noise, 0, 255).astype(np.uint8)
