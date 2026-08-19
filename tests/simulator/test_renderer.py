"""服务端针孔透视渲染器测试：确定性、针孔数学解析验证、HSV 色相、任务卡贴图、空场景。

直接测真渲染器（PinholeRenderer），不复刻生产数学；像素断言对 JPEG+噪声留容忍度。
真实 OpenCV 检测管线集成验证归 #406，这里只做轻量色相 sanity。
"""

import math
import random
from datetime import datetime

import cv2
import numpy as np
import pytest

from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS
from robot_protocol.pose import RobotPose, rpy_to_quaternion
from simulator.render.camera import CAMERA_HEIGHT, CAMERA_WIDTH, VirtualCamera
from simulator.render.renderer import (
    BLOCK_FACE_BGR,
    BLOCK_SIDE_BGR,
    TABLE_BGR,
    PinholeRenderer,
    _clip_to_near_plane,
    capture_filename,
)
from simulator.world.entities import BLOCK_EDGE, PLATE_THICKNESS, BlockColor
from simulator.world.layout import FLANGE_HOME_Z, WORKBENCH_DEFAULT_X, WORKBENCH_DEFAULT_Y, default_world

# 手算焦距：fx = (W/2) / tan(fov/2)
EXPECTED_FX = (CAMERA_WIDTH / 2.0) / math.tan(math.radians(60.0) / 2.0)


def _decode(jpeg_bytes: bytes) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return image


def _bgr_to_hsv(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    pixel = np.array([[bgr]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


# ---------- 确定性 ----------


def test_render_jpeg_deterministic_same_world_same_seed() -> None:
    world = default_world()
    renderer_a = PinholeRenderer(seed=7)
    renderer_b = PinholeRenderer(seed=7)
    first_a = renderer_a.render_jpeg(world)
    assert first_a == renderer_b.render_jpeg(world)
    # 同种子两实例噪声流同步推进：第二帧也逐字节一致
    second_a = renderer_a.render_jpeg(world)
    assert second_a == renderer_b.render_jpeg(world)
    # 同一实例连续渲染噪声逐帧推进（确定性序列），第二帧与第一帧不同
    assert second_a != first_a


def test_render_jpeg_rejects_seed_and_rng_together() -> None:
    with pytest.raises(ValueError, match="二选一"):
        PinholeRenderer(seed=1, rng=random.Random(1))


# ---------- 针孔投影解析验证 ----------


def test_pinhole_projection_matches_hand_calculation() -> None:
    """俯视正对：法兰朝下 (0,1,0,0)、默认安装偏移 dx=0.10（占位值，ADR 0018）。

    相机光心 = 法兰位置 + R_flange·(0.10, 0, 0) = (-0.402, -0.018, 0.588)；
    红块顶面中心 (-0.702, -0.118, 0.03) 相对光心 (-0.3, -0.1, -0.558)，
    相机系 (dx, -dy, -dz) = (-0.3, 0.1, 0.558)
    → u = 640 - fx·0.3/0.558，v = 480 + fx·0.1/0.558。
    """
    world = default_world()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    u, v = camera.project(view, (-0.702, -0.118, 0.03))
    assert u == pytest.approx(CAMERA_WIDTH / 2 - EXPECTED_FX * 0.3 / 0.558, abs=1e-9)
    assert v == pytest.approx(CAMERA_HEIGHT / 2 + EXPECTED_FX * 0.1 / 0.558, abs=1e-9)
    # 渲染图上该像素应为红块顶面色（JPEG+噪声容忍度）
    image = _decode(PinholeRenderer(seed=3).render_jpeg(world))
    b, g, r = (int(c) for c in image[round(v), round(u)])
    expected = BLOCK_FACE_BGR[BlockColor.RED]
    assert abs(b - expected[0]) <= 10
    assert abs(g - expected[1]) <= 10
    assert abs(r - expected[2]) <= 10


def test_camera_mount_offset_shifts_optical_center() -> None:
    """相机安装偏移（法兰局部系 dx/dy/dz）参与光心解算：位置偏移不含倾角。

    法兰朝下 yaw=0 时 R_flange=diag(1,-1,-1)：局部 (0.05, -0.02, 0.04) →
    基系 (0.05, 0.02, -0.04)（dz 为正 = 相机朝台面方向低 4cm）。
    """
    world = default_world()
    world.toolhead.camera_dx = 0.05
    world.toolhead.camera_dy = -0.02
    world.toolhead.camera_dz = 0.04
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    flange = world.toolhead.flange
    assert view.center == pytest.approx((flange.x + 0.05, flange.y + 0.02, flange.z - 0.04), abs=1e-12)
    # 光轴正下方一点投影在图像中心
    u, v = camera.project(view, (view.center[0], view.center[1], 0.0))
    assert (u, v) == pytest.approx((CAMERA_WIDTH / 2, CAMERA_HEIGHT / 2), abs=1e-9)


def test_camera_tilt_rotates_optical_axis() -> None:
    """光轴倾角 ry=θ：相机系 = 法兰系 ∘ R_y(θ)，法兰朝下时轴向基系 +X 倾。

    手算：R_y(θ)·(0,0,1) = (sinθ, 0, cosθ)，再经 R_flange=diag(1,-1,-1)
    → 基系轴 = (sinθ, 0, -cosθ)。轴线上任意点应投影到图像中心。
    """
    theta = 0.1
    world = default_world()
    world.toolhead.camera_ry = theta
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    axis = (math.sin(theta), 0.0, -math.cos(theta))
    for t in (0.1, 0.3):
        point = tuple(view.center[i] + axis[i] * t for i in range(3))
        u, v = camera.project(view, point)
        assert (u, v) == pytest.approx((CAMERA_WIDTH / 2, CAMERA_HEIGHT / 2), abs=1e-9)


def test_camera_mount_rz_rotates_image_plane_axes() -> None:
    """安装转角 rz = 绕法兰安装轴的物理转角（issue #533）：只旋转像面轴，光轴不变。

    法兰朝下、rx/ry=0 时光轴恒指基系 -Z；rz=0 图像 u 轴对应基系 +X、v 轴对应
    基系 -Y（camera.py 约定）。取光轴正下方台面点（基系 +X/+Y 偏移 0.1m）：
    - rz=π/2：+X 偏移点从 (cx+δ, cy) 移到 (cx, cy−δ)——u/v 轴对调；
    - rz=π：+X 偏移点 (cx−δ, cy)、+Y 偏移点 (cx, cy+δ)——u/v 双双反向；
    - 光轴正下方点任意 rz 下恒在图像中心（转角不动光心与光轴）。
    """
    world = default_world()
    camera = VirtualCamera()
    cx, cy, fx = camera.cx, camera.cy, camera.fx
    center = camera.view_from_toolhead(world.toolhead).center
    delta = fx * 0.1 / center[2]  # 台面偏移 0.1m 的像素位移
    p_x = (center[0] + 0.1, center[1], 0.0)
    p_y = (center[0], center[1] + 0.1, 0.0)

    for rz in (0.0, math.pi / 2, math.pi):
        world.toolhead.camera_rz = rz
        view = camera.view_from_toolhead(world.toolhead)
        # 光轴不动：光心与正下方投影恒定
        assert view.center == pytest.approx(center, abs=1e-12)
        u, v = camera.project(view, (center[0], center[1], 0.0))
        assert (u, v) == pytest.approx((cx, cy), abs=1e-9)

    world.toolhead.camera_rz = 0.0
    view0 = camera.view_from_toolhead(world.toolhead)
    u0, v0 = camera.project(view0, p_x)
    w0, _ = camera.project(view0, p_y)
    assert (u0, v0) == pytest.approx((cx + delta, cy), abs=1e-6)
    assert (w0, _) == pytest.approx((cx, cy - delta), abs=1e-6)

    world.toolhead.camera_rz = math.pi / 2
    u90, v90 = camera.project(camera.view_from_toolhead(world.toolhead), p_x)
    assert (u90, v90) == pytest.approx((cx, cy - delta), abs=1e-6)

    world.toolhead.camera_rz = math.pi
    view180 = camera.view_from_toolhead(world.toolhead)
    u180, v180 = camera.project(view180, p_x)
    w180, t180 = camera.project(view180, p_y)
    assert (u180, v180) == pytest.approx((cx - delta, cy), abs=1e-6)
    assert (w180, t180) == pytest.approx((cx, cy + delta), abs=1e-6)


# ---------- HSV 色相 sanity ----------


def test_each_block_hue_matches_detector_color_range() -> None:
    """每个方块顶面中心投影像素的 HSV 落在检测管线对应色域（容忍度：S/V 下限放宽 5）。"""
    world = default_world()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    image = _decode(PinholeRenderer(seed=11).render_jpeg(world))
    for block in world.blocks:
        bx, by = world.table_to_base(block.x, block.y)
        uv = camera.project(view, (bx, by, 0.03))
        assert uv is not None, f"{block.color} 投影在近裁剪面后"
        u, v = round(uv[0]), round(uv[1])
        assert 0 <= u < CAMERA_WIDTH and 0 <= v < CAMERA_HEIGHT, f"{block.color} 投影出画面"
        h, s, val = _bgr_to_hsv(tuple(int(c) for c in image[v, u]))
        ranges = DEFAULT_THRESHOLDS[block.color.value.upper()]
        assert any(r["H"][0] <= h <= r["H"][1] for r in ranges), f"{block.color} H={h} 不在色域"
        assert s >= min(r["S"][0] for r in ranges) - 5, f"{block.color} S={s} 过低"
        assert val >= min(r["V"][0] for r in ranges) - 5, f"{block.color} V={val} 过低"


def test_block_in_slot_renders_on_plate_surface() -> None:
    """方块落槽渲染在板面（引擎位姿驱动）：顶面 z = 板厚 + 边长 = 0.036（非旧 z=0 粗糙点）。

    这是 ADR 0019「落槽方块画在 z=0 的粗糙点由引擎位姿自然消解」的直接验证：
    方块引擎位姿（底高 0.006）决定渲染高度，板面与方块顶面 z 均正确。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    sx, sy = world.tray.slot_center(BlockColor.RED)
    world.set_block_pose(block, sx, sy, 0.0)
    world.step(500)
    pose = world.block_pose(block)
    assert pose.z == pytest.approx(PLATE_THICKNESS + BLOCK_EDGE / 2.0, abs=1e-3)
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    bx, by = world.table_to_base(sx, sy)
    uv = camera.project(view, (bx, by, PLATE_THICKNESS + BLOCK_EDGE))
    assert uv is not None
    image = _decode(PinholeRenderer(seed=5).render_jpeg(world))
    u, v = round(uv[0]), round(uv[1])
    b, g, r = (int(c) for c in image[v, u])
    expected = BLOCK_FACE_BGR[BlockColor.RED]
    assert abs(b - expected[0]) <= 10 and abs(g - expected[1]) <= 10 and abs(r - expected[2]) <= 10


# ---------- 彩色面（issue #503：颜色绑定方块局部 +Z 物理面） ----------


def _block_top_pixel(world, block) -> tuple[int, int]:
    """方块顶面中心（基系 z = 块心 z + 半边长）投影像素。"""
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    pose = world.block_pose(block)
    uv = camera.project(view, (pose.x, pose.y, pose.z + block.edge / 2.0))
    assert uv is not None
    return round(uv[0]), round(uv[1])


def test_upright_block_top_face_is_colored() -> None:
    """直立方块：朝上的面 = 局部 +Z 物理面 = 彩色（原世界朝上面语义的特例）。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    u, v = _block_top_pixel(world, block)
    image = PinholeRenderer(seed=3).render(world)
    b, g, r = (int(c) for c in image[v, u])
    expected = BLOCK_FACE_BGR[BlockColor.RED]
    assert abs(b - expected[0]) <= 10 and abs(g - expected[1]) <= 10 and abs(r - expected[2]) <= 10


def test_flipped_block_top_face_is_gray() -> None:
    """绕 X 转 180°（彩色面朝下）：朝上的面 = 局部 −Z = 中灰，不再是彩色。

    颜色绑定物理面：方块被碰翻后彩色面随体转向、朝上的面呈灰——视觉检测不到
    翻倒方块（"翻了 = 失误"在仿真里成立）。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    pose = world.block_pose(block)
    q = rpy_to_quaternion(math.pi, 0.0, 0.0)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
    )
    u, v = _block_top_pixel(world, block)
    image = PinholeRenderer(seed=3).render(world)
    b, g, r = (int(c) for c in image[v, u])
    assert abs(b - BLOCK_SIDE_BGR[0]) <= 10 and abs(g - BLOCK_SIDE_BGR[1]) <= 10 and abs(r - BLOCK_SIDE_BGR[2]) <= 10
    colored = BLOCK_FACE_BGR[BlockColor.RED]
    assert not (abs(b - colored[0]) <= 10 and abs(g - colored[1]) <= 10 and abs(r - colored[2]) <= 10), (
        "翻倒方块朝上面仍为彩色"
    )


def test_block_side_gray_not_in_any_color_range() -> None:
    """方块侧面色（中灰）：S=0，任何色域都不检出（防 HSV 误检，与台面灰同约束）。"""
    h, s, _v = _bgr_to_hsv(BLOCK_SIDE_BGR)
    assert s == 0
    for ranges in DEFAULT_THRESHOLDS.values():
        assert not any(r["H"][0] <= h <= r["H"][1] and r["S"][0] <= s and r["V"][0] <= _v for r in ranges)


def test_table_gray_not_in_any_color_range() -> None:
    """台面灰 S=0：任何色域都不检出（防 HSV 误检）。"""
    h, s, _v = _bgr_to_hsv((128, 128, 128))
    assert s == 0
    for ranges in DEFAULT_THRESHOLDS.values():
        assert not any(r["H"][0] <= h <= r["H"][1] and r["S"][0] <= s and r["V"][0] <= _v for r in ranges)


# ---------- 任务卡贴图 ----------


def _blue_texture_png() -> bytes:
    texture = np.full((40, 60, 3), (255, 0, 0), dtype=np.uint8)  # 纯蓝
    ok, encoded = cv2.imencode(".png", texture)
    assert ok
    return encoded.tobytes()


def test_task_card_texture_warped_into_render() -> None:
    """卡 1 贴纯蓝图（cv2 生成 fixture，不依赖 data/）：渲染后卡片区域出现贴图内容；
    卡 2 为空引用 → 占位卡（白底），不含贴图蓝。"""
    world = default_world()
    world.task_cards[0].image = _blue_texture_png()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    image = _decode(PinholeRenderer(seed=5).render_jpeg(world))

    def sample(table_x: float, table_y: float) -> tuple[int, int, int]:
        bx, by = world.table_to_base(table_x, table_y)
        u, v = camera.project(view, (bx, by, 0.001))
        return tuple(int(c) for c in image[round(v), round(u)])

    # 卡 1（工作台局部 (0.05, 0.16)）中心偏一点（避开边界）：贴图蓝
    b, g, r = sample(0.07, 0.18)
    assert b >= 200 and g <= 60 and r <= 60
    # 卡 2（(0.05, -0.16)）：占位白卡
    b2, g2, r2 = sample(0.07, -0.18)
    assert b2 >= 200 and g2 >= 200 and r2 >= 200


def test_task_card_texture_orientation_in_camera() -> None:
    """任务卡贴图方向：法兰朝下相机图中，图片顶部应落在卡片 +Y 侧（issue #441 回归）。

    方向性图案（上红下蓝）贴到卡 1，渲染后卡 +Y 侧采样为红、-Y 侧为蓝；
    颠倒即回归（曾把图片上下翻转 180°，根因见 renderer._warp_texture）。
    """
    world = default_world()
    texture = np.zeros((80, 120, 3), dtype=np.uint8)
    texture[:40, :] = (0, 0, 255)  # 图片上半：红（BGR）
    texture[40:, :] = (255, 0, 0)  # 图片下半：蓝
    ok, encoded = cv2.imencode(".png", texture)
    assert ok
    world.task_cards[0].image = encoded.tobytes()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    image = _decode(PinholeRenderer(seed=5).render_jpeg(world))

    def sample(table_x: float, table_y: float) -> tuple[int, int, int]:
        bx, by = world.table_to_base(table_x, table_y)
        u, v = camera.project(view, (bx, by, 0.001))
        return tuple(int(c) for c in image[round(v), round(u)])

    # 卡 1 中心 (0.05, 0.16)，半宽 0.06/0.045：+Y 侧应见图片顶部（红）、-Y 侧见底部（蓝）
    b, g, r = sample(0.05, 0.18)
    assert r >= 200 and b <= 60
    b2, g2, r2 = sample(0.05, 0.14)
    assert b2 >= 200 and r2 <= 60


def test_task_card_undecodable_bytes_raise() -> None:
    world = default_world()
    world.task_cards[0].image = b"\x00\x01\x02not-an-image"
    with pytest.raises(ValueError, match="无法解码"):
        PinholeRenderer(seed=5).render(world)


# ---------- 偏转姿态遮挡关系（issue #494） ----------


def _tilt_flange(world, pitch_deg: float) -> None:
    """法兰从朝下姿态叠加 pitch（点动同口径 RPY Z-Y-X），保持在默认拍照位。"""
    q = rpy_to_quaternion(math.pi, math.radians(pitch_deg), 0.0)
    world.move_flange(
        RobotPose(x=WORKBENCH_DEFAULT_X, y=WORKBENCH_DEFAULT_Y, z=FLANGE_HOME_Z, qw=q[0], qx=q[1], qy=q[2], qz=q[3])
    )


def _count_near_bgr(image: np.ndarray, bgr: tuple[int, int, int], tol: int = 8) -> int:
    diff = np.abs(image.astype(np.int16) - np.array(bgr, dtype=np.int16)).max(axis=2)
    return int((diff <= tol).sum())


def test_tilted_flange_keeps_all_block_colors_visible() -> None:
    """法兰偏转 20° 后台面上六色块必须全部可见（issue #494 回归）。

    旧画家算法按面片平均深度排序：偏转后台面大面片深度范围与小面片交织，
    台面/托盘板被错序后画，涂盖物理上在其前方的方块面片（未被任何剔除）。
    逐像素深度缓冲修复后遮挡关系与姿态无关。
    """
    world = default_world(seed=42)
    _tilt_flange(world, 20.0)
    image = PinholeRenderer(seed=42).render(world)
    for color, bgr in BLOCK_FACE_BGR.items():
        assert _count_near_bgr(image, bgr) > 200, f"偏转姿态下 {color} 面片丢失"


def test_tilted_flange_keeps_task_card_visible() -> None:
    """法兰偏转 + 光轴倾角下任务卡不得被台面涂盖（issue #494 回归）。

    复现位姿（相机 rx=5°、pitch=10°）下旧排序中卡片平均深度大于台面均值，
    台面后画把 TASK 1 卡片整张涂盖；深度缓冲后贴图像素保留。
    """
    world = default_world(seed=42)
    world.toolhead.camera_rx = math.radians(5.0)
    world.task_cards[0].image = _blue_texture_png()
    _tilt_flange(world, 10.0)
    image = PinholeRenderer(seed=42).render(world)
    blue_px = int(((image[..., 0] >= 200) & (image[..., 1] <= 60) & (image[..., 2] <= 60)).sum())
    assert blue_px > 500, "偏转姿态下任务卡贴图被涂盖"


# ---------- 近裁剪（issue #499） ----------


def test_clip_to_near_plane_keeps_front_part() -> None:
    """横跨近裁剪面的凸多边形逐角裁剪：只裁去过近部分，角点数与交点正确。"""
    # 正方形四角：近端两角 z=0.005（过近），远端两角 z=0.03
    corners = [(-1.0, 0.0, 0.005), (1.0, 0.0, 0.005), (1.0, 0.0, 0.03), (-1.0, 0.0, 0.03)]
    attrs = [(0.0, 10.0), (24.0, 10.0), (24.0, 0.0), (0.0, 0.0)]
    clipped, clipped_attrs = _clip_to_near_plane(corners, 0.01, attrs)
    assert len(clipped) == 4  # 裁掉近端两角 → 新四边形（2 原角 + 2 交点）
    assert all(z == pytest.approx(0.01) or z > 0.01 for _, _, z in clipped)
    # 交点落在近端两角所在的竖直边上（x=±1），z 恰为近裁剪面
    xs = sorted(x for x, _, z in clipped if z == pytest.approx(0.01))
    assert xs == pytest.approx([-1.0, 1.0])
    # 纹理坐标随角点同分割比插值（边两端 v 从 10 → 0，交点 v=8）
    edge_points = sorted(a for a, (_, _, z) in zip(clipped_attrs, clipped, strict=True) if z == pytest.approx(0.01))
    assert [v for pair in edge_points for v in pair] == pytest.approx([0.0, 8.0, 24.0, 8.0])


def test_clip_to_near_plane_drops_fully_behind_face() -> None:
    """整面位于近裁剪面之后 → 裁空（调用方据此丢弃）。"""
    corners = [(0.0, 0.0, 0.001), (1.0, 0.0, 0.001), (1.0, 1.0, 0.002), (0.0, 1.0, 0.002)]
    clipped, _ = _clip_to_near_plane(corners, 0.01)
    assert clipped == []


def test_large_tilt_keeps_table_visible() -> None:
    """法兰大角度倾斜时工作台（台面）不得整面丢失（issue #499 回归）。

    旧近裁剪「任一角点过近整面剔除」：台面 ±0.6m 大四边形在 45°+ 倾斜时近端
    角点落到近裁剪面之后（相机系 z 转负），整张台面被抹掉；逐角裁剪后视野内
    部分保留。（90° 平视时台面凹陷角 ≈34.7° 超出垂直半视场 ≈23.4°，物理上
    不可见，不在断言范围。）
    """
    world = default_world(seed=42)
    renderer = PinholeRenderer(seed=42)
    _tilt_flange(world, 45.0)
    image = renderer.render(world)
    assert _count_near_bgr(image, TABLE_BGR, tol=6) > 100_000, "45° 倾斜下台面整面丢失"
    _tilt_flange(world, 60.0)
    image = renderer.render(world)
    assert _count_near_bgr(image, TABLE_BGR, tol=6) > 50_000, "60° 倾斜下台面整面丢失"


# ---------- 空场景 ----------


def test_empty_scene_renders_without_crash() -> None:
    """方块全被移出视野（工作台局部 x=-10）：正常渲染出完整尺寸 JPEG。

    位姿经引擎写入（set_block_pose，实体 = 引擎刚体视图，ADR 0019）后渲染器
    从引擎读位姿，方块真正移出画面。
    """
    world = default_world()
    for block in world.blocks:
        world.set_block_pose(block, -10.0, 0.0, block.yaw)
    jpeg = PinholeRenderer(seed=13).render_jpeg(world)
    image = _decode(jpeg)
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)


# ---------- 真机命名 ----------


def test_capture_filename_follows_real_machine_format() -> None:
    name = capture_filename(datetime(2026, 8, 14, 9, 30, 5, 123456))
    assert name == "00_202608140930051234.jpeg"


# ---------- 镜头畸变（issue #504：投影数学单一来源，渲染与 project 同源） ----------


def test_project_camera_matches_opencv() -> None:
    """project_camera 与 cv2.projectPoints 对拍（独立 oracle，含边缘大角度点）。

    畸变取非零组合 (-0.1, 0.02, 0.001, -0.0005, 0.0)（OpenCV 惯例次序 k1,k2,p1,p2,k3），
    手写归一化坐标域公式 vs OpenCV 同一模型逐点差 < 1e-6；零畸变退化线性公式。
    """
    distortion = (-0.1, 0.02, 0.001, -0.0005, 0.0)
    camera = VirtualCamera(distortion=distortion)
    # 相机系点（z>0 视区前）：含边缘大角度（xn≈0.5~0.8）与主点方向点
    points = [
        (0.0, 0.0, 0.5),
        (0.3, 0.0, 0.5),
        (-0.4, 0.3, 0.5),
        (0.25, 0.4, 0.5),
        (-0.3, -0.35, 0.5),
        (0.1, 0.2, 0.5),
        (0.05, -0.05, 0.5),
    ]
    k = np.array([[camera.fx, 0.0, camera.cx], [0.0, camera.fy, camera.cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    proj, _ = cv2.projectPoints(
        np.asarray(points, dtype=np.float64), np.zeros(3), np.zeros(3), k, np.asarray(distortion, dtype=np.float64)
    )
    for (x, y, z), (u, v) in zip(points, proj[:, 0], strict=True):
        pu, pv = camera.project_camera(x, y, z)
        assert pu == pytest.approx(float(u), abs=1e-6)
        assert pv == pytest.approx(float(v), abs=1e-6)
    # 零畸变退化：project_camera 与线性公式 fx·x/z+cx, fy·y/z+cy 一致
    plain = VirtualCamera()
    for x, y, z in points:
        pu, pv = plain.project_camera(x, y, z)
        assert pu == pytest.approx(plain.fx * x / z + plain.cx, abs=1e-9)
        assert pv == pytest.approx(plain.fy * y / z + plain.cy, abs=1e-9)


def test_distortion_shifts_edge_pixel_inward() -> None:
    """k1=-0.1（桶形畸变）：边缘点向主点收拢，主点方向不变量（光轴点不动）。"""
    camera = VirtualCamera(distortion=(-0.1, 0.0, 0.0, 0.0, 0.0))
    z = 0.5
    x = 0.3 * z  # xn = 0.3
    u, _ = camera.project_camera(x, 0.0, z)
    # 手算：r2 = 0.09，radial = 1 - 0.1·0.09 = 0.991，xd = 0.3·0.991 = 0.2973
    assert u == pytest.approx(camera.fx * 0.2973 + camera.cx, abs=1e-9)
    # 桶形畸变（k1<0）把边缘点拉向主点：带畸变 |u-cx| < 无畸变 |u-cx|
    assert abs(u - camera.cx) < abs(camera.fx * x / z)
    # 畸变不动光轴点：主点方向 (0,0,z) 投影仍为图像中心
    uc, vc = camera.project_camera(0.0, 0.0, z)
    assert (uc, vc) == pytest.approx((camera.cx, camera.cy), abs=1e-12)


def test_distorted_render_matches_projection() -> None:
    """畸变渲染与投影同源（最重要）：RED 方块顶面中心经 project 的像素在渲染图为红块顶面色。

    k1=-0.15 桶形畸变把边缘像素向内偏移数十像素（明显不同于无畸变位置）；渲染 uvs 与
    project 出自同一 VirtualCamera/project_camera（单一数学来源），两侧一致才保闭环
    （e2e 标定同相机同源）。
    """
    camera = VirtualCamera(distortion=(-0.15, 0.0, 0.0, 0.0, 0.0))
    renderer = PinholeRenderer(camera=camera, seed=3)
    world = default_world()
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    pose = world.block_pose(block)
    view = camera.view_from_toolhead(world.toolhead)
    uv = camera.project(view, (pose.x, pose.y, pose.z + block.edge / 2.0))
    assert uv is not None
    u, v = round(uv[0]), round(uv[1])
    assert 0 <= u < CAMERA_WIDTH and 0 <= v < CAMERA_HEIGHT, f"畸变投影出画面 {(u, v)}"
    image = _decode(renderer.render_jpeg(world))
    b, g, r = (int(c) for c in image[v, u])
    expected = BLOCK_FACE_BGR[BlockColor.RED]
    assert abs(b - expected[0]) <= 10 and abs(g - expected[1]) <= 10 and abs(r - expected[2]) <= 10
