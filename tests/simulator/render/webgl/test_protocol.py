"""WebGL 出图协议纯数学测试（render/webgl/protocol.py + camera.py，L0，无浏览器可跑）。

锁 view_matrix 组装与 CapturePayload.from_snapshot 映射契约（Python↔JS 矩阵约定
单一来源，issue #752 风险登记「JS/Python 矩阵约定漂移」的 Python 侧防线；JS 侧
矩阵组装由 node 单测 tests/simulator/panel_js/scene_math.test.mjs 锁）。#923 后
矩阵组装唯一实现在 render/camera.py（自 protocol.py 迁入），snapshot → payload
的字段映射（光照完整定义/腕部光参数与开关/材质完整档案/畸变直传 JS）也在此锁——
不需要浏览器。
"""

import numpy as np
import pytest
from render_testkit import make_render_state

from simulator.render.camera import VirtualCamera, view_matrix_from_camera_view
from simulator.render.webgl.protocol import CapturePayload
from simulator.world.layout import default_world


def test_view_matrix_maps_world_point_to_camera_frame() -> None:
    """view_matrix（列主序 4×4）把基系点映射为出图页相机系坐标。

    view_matrix = R_T^T（R_T = R_C·Rx(π)，见 camera.py view_matrix_from_camera_view
    docstring：three 相机视线沿 -Z，CameraView 相机系 +z 沿光轴，需翻转 π 对齐）。
    对任意点，结果必须是 camera.to_camera 结果经 Rx(π) 翻转（y/z 取反）——这是
    Python↔JS 视图矩阵约定的 Python 侧防线（渲染与投影同源，像素方向一致）。
    """
    world = default_world()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    # 列主序 16 元 → 数学矩阵（elements[col*4+row] = M[row, col]；order="F" 复原）
    matrix = np.asarray(view_matrix_from_camera_view(view)).reshape(4, 4, order="F")
    flip = np.diag([1.0, -1.0, -1.0])
    for point in ((world.workbench.x + 0.1, world.workbench.y - 0.2, 0.03), (-0.702, -0.118, 0.03)):
        cam = camera.to_camera(view, point)
        expected = flip @ np.asarray(cam, dtype=np.float64)  # 视线翻转（y/z 取反）
        homo = matrix @ np.asarray([point[0], point[1], point[2], 1.0], dtype=np.float64)
        assert homo[3] == pytest.approx(1.0)
        assert (float(homo[0]), float(homo[1]), float(homo[2])) == pytest.approx(tuple(expected), abs=1e-9)


def test_view_matrix_orthonormal_rotation_part() -> None:
    """view_matrix 的旋转部分是正交矩阵（行列式 +1，正交）：3×3 左上角块。"""
    world = default_world()
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    matrix = np.asarray(view_matrix_from_camera_view(view)).reshape(4, 4, order="F")
    rot = matrix[:3, :3]
    assert np.allclose(rot @ rot.T, np.eye(3), atol=1e-12)
    assert np.linalg.det(rot) == pytest.approx(1.0, abs=1e-12)


def test_capture_payload_from_snapshot_maps_fields() -> None:
    """from_snapshot：不可变 RenderSnapshot → 出图载荷的完整映射（#923 契约）。

    - view = 快照序列化（与 panel_view 同构）；相机参数 = CameraFrame 内参/矩阵直传；
    - lighting = active 预设完整定义 + 阴影/PT 参数；wrist = 腕部光参数定义、
      wrist_light = 开关（世界真值）；
    - materials = {surface: 完整档案}（Python 已校验，JS 零 fetch）；
    - distortion 五系数全量直传（None/全零 = 无畸变）；engine/pt_samples 原样。
    """
    world = default_world()
    state = make_render_state()
    state.set_lighting("dim")
    state.set_distortion((-0.2, 0.05, 0.001, -0.002, 0.01))
    snapshot = state.snapshot(world, VirtualCamera())
    payload = CapturePayload.from_snapshot(snapshot, engine="pathtrace", pt_samples=8)

    assert payload.view == world.panel_view()
    assert payload.width == 3072 and payload.height == 2048
    assert payload.fx == snapshot.camera.fx
    assert payload.view_matrix == list(snapshot.camera.view_matrix)
    # 光照：active 预设完整定义 + shadow/pathtrace 参数（snake_case 键与 yaml 一致）
    assert payload.lighting["preset"]["ambient"]["intensity"] == 0.28  # dim 档
    assert payload.lighting["preset"]["sun"]["cast_shadow"] is True
    assert payload.lighting["shadow"]["map_size"] == 2048
    assert payload.lighting["pathtrace"]["key_light_size"] == 0.5
    # 腕部光：参数定义 + 开关（世界真值 = toolhead.light_on，默认开）
    assert payload.wrist["intensity"] == 0.8
    assert payload.wrist_light is True
    # 材质：默认激活档的完整档案（baseColor 已是 int）
    assert payload.materials["table"]["name"] == "painted_steel"
    assert isinstance(payload.materials["table"]["baseColor"], int)
    assert payload.materials["tray_board"]["surface"] == "tray_board"
    # 畸变（OpenCV 次序 (k1,k2,p1,p2,k3)）与引擎参数原样直传
    assert payload.distortion == (-0.2, 0.05, 0.001, -0.002, 0.01)
    assert payload.engine == "pathtrace"
    assert payload.pt_samples == 8


def test_capture_payload_as_evaluate_args_serializes_fields() -> None:
    """CapturePayload 序列化即 page.evaluate 实参（契约单一来源，字段直传 JS）。"""
    payload = CapturePayload.from_snapshot(
        make_render_state().snapshot(default_world(), VirtualCamera()),
        engine="raster",
        pt_samples=None,
    )
    args = payload.as_evaluate_args()
    assert args["view"] == payload.view
    assert args["lighting"] == payload.lighting
    assert args["wrist"] == payload.wrist
    assert args["wrist_light"] == payload.wrist_light
    assert args["materials"] == payload.materials
    assert args["distortion"] == payload.distortion
    assert args["engine"] == "raster"
    assert args["pt_samples"] is None


def test_snapshot_camera_frame_eye_uvw_consistent() -> None:
    """CameraFrame 的 eye/u/v/w 与 view_matrix 一致（native 光线生成所需，PR-C 消费）。"""
    world = default_world()
    frame = make_render_state().snapshot(world, VirtualCamera()).camera
    matrix = np.asarray(frame.view_matrix).reshape(4, 4, order="F")
    # eye 的齐次逆变换 = 世界原点（view_matrix @ [eye,1] = 0）：平移列即 -R·eye
    assert matrix[:3, 3] == pytest.approx(-(matrix[:3, :3] @ np.asarray(frame.eye)), abs=1e-9)
    # u/v/w 为正交单位基（相机系三轴的基系表示）
    basis = np.column_stack([frame.u, frame.v, frame.w])
    assert np.allclose(basis.T @ basis, np.eye(3), atol=1e-12)
