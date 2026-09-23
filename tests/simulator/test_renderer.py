# SPDX-License-Identifier: Apache-2.0
"""渲染层纯 Python 测试：camera.py 投影数学（保留，issue #752）与照片命名 +
RenderState/CaptureService 行为（#923/ADR 0025，快照架构的 L0/L1 锁）。

渲染内容语义在 `tests/simulator/render/webgl/`（真实 WebGLRenderer + skipif）；
本文件锁：投影数学单测（纯 Python、无 I/O，CI 可跑）、`capture_filename` 真机
命名回归、相机视场角（#1413：帧级 fov 覆盖重算 fx/fy + RenderState 流动到快照 +
validate_camera_fov 单一校验点）、RenderState 状态切换与快照隔离（世界继续变化
不影响旧快照）、CaptureService 生命周期只走公开 interface。
"""

import math
from datetime import datetime

import numpy as np
import pytest

from simulator.render.camera import CAMERA_HEIGHT, CAMERA_WIDTH, VirtualCamera
from simulator.render.renderer import capture_filename
from simulator.world.layout import default_world

# 默认档 fx 硬编码数值锚（独立 oracle：实机 camera_model.json 实测焦距，
# intrinsics_estimate.estimated_focal_px = 3458.3603824982224，#1904）——不复刻生产
# 公式（fx_from_fov 单实现已锁），防「生产与测试同式改错仍绿」lockstep
EXPECTED_FX = 3458.3603824982224


# ---------- 针孔投影解析验证（camera.py 投影数学单一来源） ----------


def test_projection_matches_hand_calculation() -> None:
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


# ---------- 真机命名 ----------


def test_capture_filename_follows_real_machine_format() -> None:
    name = capture_filename(datetime(2026, 8, 14, 9, 30, 5, 123456))
    assert name == "00_202608140930051234.jpeg"


# ---------- 镜头畸变（issue #504：投影数学单一来源） ----------


def test_project_camera_matches_opencv() -> None:
    """project_camera 与 cv2.projectPoints 对拍（独立 oracle，含边缘大角度点）。

    畸变取非零组合 (-0.1, 0.02, 0.001, -0.0005, 0.0)（OpenCV 惯例次序 k1,k2,p1,p2,k3），
    手写归一化坐标域公式 vs OpenCV 同一模型逐点差 < 1e-6；零畸变退化线性公式。
    """
    import cv2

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


# ---------- 相机视场角（#1413：帧级 FOV 覆盖，物理变焦语义） ----------

# 40°/80° 端点 fx 硬编码数值锚（独立 oracle：1536/tan(20°)、1536/tan(40°)）——
# 不复刻生产公式（fx_from_fov 单实现已锁），防「生产与测试同式改错仍绿」lockstep
FOV_FX_ANCHORS = {40.0: 4220.1253162823, 80.0: 1830.5335182247068}


def test_frame_from_world_snapshot_fov_override_scales_fx() -> None:
    """#1413：frame_from_world_snapshot(fov_deg=...) 按 fx_from_fov 重算本帧内参
    （40°/80° 端点硬编码数值锚核算），主点/分辨率保持相机实例构造期值；
    缺省 fov_deg=None 不动构造期内参（既有契约不破）。"""
    camera = VirtualCamera()
    world = default_world(seed=42)
    for fov_deg, expected_fx in FOV_FX_ANCHORS.items():
        frame = camera.frame_from_world_snapshot(world.render_snapshot(), fov_deg=fov_deg)
        assert frame.fx == pytest.approx(expected_fx)
        assert frame.fy == pytest.approx(expected_fx)
        assert frame.cx == camera.cx and frame.cy == camera.cy
        assert frame.width == CAMERA_WIDTH and frame.height == CAMERA_HEIGHT
    default_frame = camera.frame_from_world_snapshot(world.render_snapshot())
    assert default_frame.fx == pytest.approx(EXPECTED_FX)
    assert default_frame.fy == pytest.approx(EXPECTED_FX)


def test_render_state_camera_fov_flows_into_snapshot() -> None:
    """#1413：RenderState.set_camera_fov 改运行态，快照 CameraFrame.fx/fy 随
    40°/80° 端点值重算（双端出图唯一上游，WebGL/OptiX 消费同一快照零改动）；
    默认与相机构造期内参一致（既有契约不破）；越界拒绝且运行态不变。"""
    from render_testkit import make_render_state

    world = default_world(seed=42)
    state = make_render_state()
    camera = VirtualCamera()
    default_frame = state.snapshot(world, camera).camera
    assert default_frame.fx == pytest.approx(EXPECTED_FX)
    state.set_camera_fov(40.0)
    frame40 = state.snapshot(world, camera).camera
    assert frame40.fx == pytest.approx(FOV_FX_ANCHORS[40.0])
    assert frame40.fy == pytest.approx(frame40.fx)
    state.set_camera_fov(80.0)
    frame80 = state.snapshot(world, camera).camera
    assert frame80.fx == pytest.approx(FOV_FX_ANCHORS[80.0])
    assert state.view().camera_fov_deg == pytest.approx(80.0)
    assert state.view().camera_fov_payload() == {"horizontal_fov_deg": pytest.approx(80.0)}
    from simulator.world.errors import SimulatorError

    with pytest.raises(SimulatorError, match="超出可调范围"):
        state.set_camera_fov(35.0)
    assert state.view().camera_fov_deg == pytest.approx(80.0)


def test_validate_camera_fov_single_validation_point() -> None:
    """#1413：validate_camera_fov 全仓唯一校验点——边界值（40°/80°）合法、
    越界/非数值/bool 伪装整数拒绝。"""
    from simulator.config.mount import validate_camera_fov
    from simulator.world.errors import SimulatorError

    assert validate_camera_fov(40.0) == 40.0
    assert validate_camera_fov(80.0) == 80.0
    for bad in (39.9, 80.1, "wide", True, None):
        with pytest.raises(SimulatorError):
            validate_camera_fov(bad)


# ---------- RenderState / CaptureService（#923 / ADR 0025） ----------


def test_render_state_switches_and_views() -> None:
    """RenderState 状态切换 + 冻结只读视图：set_lighting/set_material/set_distortion
    原子替换，view() 读到新值；未知预设 id / 错配档案当场抛错。"""
    from render_testkit import make_render_state

    state = make_render_state()
    view = state.view()
    assert view.lighting == "default"
    assert dict(view.materials) == {"table": "painted_steel", "tray_board": "tray_default"}
    assert view.distortion == (0.0, 0.0, 0.0, 0.0, 0.0)

    state.set_lighting("dim")
    state.set_material("table", "white_paper")
    state.set_distortion((0.1, 0.0, 0.0, 0.0, 0.0))
    view = state.view()
    assert view.lighting == "dim"
    assert dict(view.materials)["table"] == "white_paper"
    assert view.distortion == (0.1, 0.0, 0.0, 0.0, 0.0)
    # 视图载荷：完整光照定义（含 active/preset）与完整材质档案
    payload = view.lighting_payload()
    assert payload["active"] == "dim"
    assert payload["preset"]["ambient"]["intensity"] == 0.28
    assert view.materials_payload()["table"]["name"] == "white_paper"
    assert view.distortion_payload() == {"k1": 0.1, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}

    # 错误语义（不兜底）：未知预设 / 跨组档案 / 非法畸变长度
    from simulator.world.errors import SimulatorError

    with pytest.raises(SimulatorError, match="morning"):
        state.set_lighting("morning")
    with pytest.raises(SimulatorError, match="tray_default"):
        state.set_material("table", "tray_default")
    with pytest.raises(ValueError, match="5"):
        state.set_distortion((0.1, 0.2))
    # 非法切换零触碰（状态不变）
    assert state.view().lighting == "dim"


def test_render_state_snapshot_isolation() -> None:
    """快照隔离（ADR 0025 决策 4）：RenderSnapshot 生成后世界继续变化不影响旧
    快照（快照只消费生成时刻的世界），腕部光开关读世界真值、active 定义随状态。"""
    from render_testkit import make_render_state

    from simulator.render.camera import VirtualCamera

    world = default_world(seed=42)
    state = make_render_state()
    snapshot = state.snapshot(world, VirtualCamera())
    assert snapshot.active_lighting == "default"
    assert snapshot.wrist_light is True  # 世界真值（toolhead.light_on 默认开）
    assert snapshot.world.as_view_dict() == world.panel_view()

    # 世界变化 + 状态切换：旧快照保持生成时刻读数
    world.toolhead.light_on = False
    red = next(b for b in world.blocks if b.color.value == "red")
    world.set_block_pose(red, -0.1, -0.1, 0.5)
    state.set_lighting("ambient_only")
    assert snapshot.wrist_light is True  # 旧快照不随世界翻转
    assert snapshot.active_lighting == "default"
    old_red = next(b for b in snapshot.world.blocks if b.color == "red")
    assert (old_red.x, old_red.y) != (-0.1, -0.1)
    # 新快照反映新状态
    fresh = state.snapshot(world, VirtualCamera())
    assert fresh.wrist_light is False
    assert fresh.active_lighting == "ambient_only"


def test_capture_service_lifecycle_public_interface() -> None:
    """CaptureService 生命周期只走公开 interface：prepare 构造首份快照喂
    renderer.prepare、render/render_jpeg 每次构造新快照、close 幂等委托 renderer。"""
    from render_testkit import FakeJpegRenderer, make_capture_service

    world = default_world(seed=42)
    fake = FakeJpegRenderer()
    capture = make_capture_service(world, renderer=fake)
    capture.prepare()
    assert fake.prepare_calls == 1
    assert len(fake.snapshots) == 1

    jpeg = capture.render_jpeg()
    assert jpeg[:2] == b"\xff\xd8"  # JPEG 魔数（FakeJpegRenderer 经基类 cv2 编码）
    image = capture.render()
    assert image.shape == (2048, 3072, 3)
    assert len(fake.snapshots) == 3  # prepare + render_jpeg + render 各一份新快照

    capture.close()
    capture.close()
    assert (
        fake.close_calls == 1
    )  # #961：close 幂等在 service 层（closed 标志），renderer 单次关闭；close 后 render 拒绝（不复活）由 test_panel_optix_profile 锁定
