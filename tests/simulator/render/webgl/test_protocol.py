# SPDX-License-Identifier: Apache-2.0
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
    - distortion 五系数全量直传（None/全零 = 无畸变）；tray_line_width 运行值
      （#1350）与 exposure 运行值（#1414）与 grain 运行值（#1419）直传；
      engine/pt_samples 原样。
    """
    world = default_world()
    state = make_render_state()
    state.set_lighting("dim")
    state.set_distortion((-0.2, 0.05, 0.001, -0.002, 0.01))
    state.set_tray_line_width(0.00035)
    state.set_exposure(1.5)
    state.set_grain(0.02)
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
    assert payload.lighting["pathtrace"]["key_light_size"] == 0.65  # #1418：0.5→0.65 阴影半影加宽
    # 腕部光：参数定义 + 开关（世界真值 = toolhead.light_on，默认开）
    assert payload.wrist["intensity"] == 0.8
    assert payload.wrist_light is True
    # 材质：默认激活档的完整档案（baseColor 已是 int）
    assert payload.materials["table"]["name"] == "painted_steel"
    assert isinstance(payload.materials["table"]["baseColor"], int)
    assert payload.materials["tray_board"]["surface"] == "tray_board"
    # 畸变（OpenCV 次序 (k1,k2,p1,p2,k3)）与引擎参数原样直传
    assert payload.distortion == (-0.2, 0.05, 0.001, -0.002, 0.01)
    # 托盘框线线宽（#1350）：快照运行值直传（出图页 decal 栅格化消费）
    assert payload.tray_line_width == pytest.approx(0.00035)
    # 通光量（#1414）：快照运行值直传（tone map pass 在 Neutral 曲线前乘）
    assert payload.exposure == pytest.approx(1.5)
    # 出图颗粒（#1419）：快照运行值直传（finish pass 在 tone map 后线性域加噪）
    assert payload.grain == pytest.approx(0.02)
    assert payload.engine == "pathtrace"
    assert payload.pt_samples == 8


def test_capture_payload_fx_follows_fov_override() -> None:
    """#1413（SP-P2-1）：CameraFrame.fx/fy 随 fov 覆盖变化 → CapturePayload.fx/fy
    一致直传（from_snapshot 纯映射契约，无 skipif）——默认 60° 与构造期内参一致、
    45° 覆盖传导到 payload 且确实改变（防未来有人「等价优化」掉 fx 直传静默断链）。"""
    world = default_world()
    state = make_render_state()
    camera = VirtualCamera()
    payload_default = CapturePayload.from_snapshot(state.snapshot(world, camera), engine=None, pt_samples=None)
    assert payload_default.fx == pytest.approx(camera.fx)  # 60° 缺省 = 构造期内参
    assert payload_default.fy == pytest.approx(camera.fx)
    state.set_camera_fov(45.0)
    snapshot45 = state.snapshot(world, camera)
    payload45 = CapturePayload.from_snapshot(snapshot45, engine=None, pt_samples=None)
    # 映射契约：fx/fy 直传（payload 字段 = 快照相机内参，零变换）
    assert payload45.fx == snapshot45.camera.fx
    assert payload45.fy == snapshot45.camera.fy
    # 视场变化真的传导到出图载荷（45° ≠ 60° 构造期内参）
    assert payload45.fx != pytest.approx(payload_default.fx)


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
    assert args["tray_line_width"] == payload.tray_line_width
    assert args["engine"] == "raster"
    assert args["pt_samples"] is None


def test_capture_payload_card_texture_refs_serialize_with_slot_order() -> None:
    """card_texture_refs 序列化（#960）：从 snapshot.card_textures 生成、按 slot 升序、
    键名稳定（slot_index/width/height/fingerprint）；载荷不内嵌 RGB bytes——像素
    只经 renderer 的 texture_updates 增量通道下发。"""
    import cv2
    import numpy as np

    world = default_world()
    ok, buffer = cv2.imencode(".png", np.full((16, 12, 3), 60, dtype=np.uint8))
    assert ok
    world.set_card_image(2, buffer.tobytes())
    snapshot = make_render_state().snapshot(world, VirtualCamera())
    payload = CapturePayload.from_snapshot(snapshot, engine=None, pt_samples=None)

    # refs 与快照 card_textures 一一对应（slot 升序）
    assert [ref.slot_index for ref in payload.card_texture_refs] == [1, 2]
    ref1, ref2 = payload.card_texture_refs
    texture2 = next(t for t in snapshot.card_textures if t.slot_index == 2)
    assert (ref2.width, ref2.height, ref2.fingerprint) == (texture2.width, texture2.height, texture2.fingerprint)
    assert (ref1.width, ref1.height) == (212, 300)  # 槽 1 无图 → Python 占位卡（A5 竖版，#1423）

    # 序列化键名稳定、不携带像素本体
    serialized = payload.as_evaluate_args()["card_texture_refs"]
    assert [item["slot_index"] for item in serialized] == [1, 2]
    for item in serialized:
        assert set(item) == {"slot_index", "width", "height", "fingerprint"}
        assert "rgb8" not in item and "rgb_b64" not in item
    flat = repr(payload.as_evaluate_args())
    assert "rgb_b64" not in flat and texture2.rgb8[:16].hex() not in flat


def test_card_texture_update_serialization_flattens_ref() -> None:
    """CardTextureUpdate（renderer→浏览器增量通道）：序列化展平 ref 字段 + base64 RGB，
    不进 CapturePayload/as_evaluate_args（每帧载荷只带 refs，#960）。"""
    import base64

    from simulator.render.webgl.protocol import CardTextureRef, CardTextureUpdate

    update = CardTextureUpdate(
        ref=CardTextureRef(slot_index=1, width=2, height=1, fingerprint="abc"),
        rgb_b64=base64.b64encode(b"\x01\x02\x03\x04\x05\x06").decode("ascii"),
    )
    assert update.as_dict() == {
        "slot_index": 1,
        "width": 2,
        "height": 1,
        "fingerprint": "abc",
        "rgb_b64": update.rgb_b64,
    }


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
