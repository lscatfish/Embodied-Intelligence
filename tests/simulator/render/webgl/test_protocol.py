# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图协议纯数学测试（render/webgl/protocol.py，L0，无浏览器可跑）。

锁 view_matrix 组装与 CapturePayload 序列化契约（Python↔JS 矩阵约定单一来源，
issue #752 风险登记「JS/Python 矩阵约定漂移」的 Python 侧防线；JS 侧矩阵组装由
node 单测 tests/simulator/panel_js/scene_math.test.mjs 锁）。畸变载荷契约与
set_distortion 校验（#795 GLSL 后处理）也在此锁——不需要浏览器。
"""

from dataclasses import replace

import numpy as np
import pytest

from simulator.render.camera import VirtualCamera
from simulator.render.webgl.protocol import CapturePayload, view_matrix_from_camera_view
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.layout import default_world


def test_view_matrix_maps_world_point_to_camera_frame() -> None:
    """view_matrix（列主序 4×4）把基系点映射为出图页相机系坐标。

    view_matrix = R_T^T（R_T = R_C·Rx(π)，见 protocol.py docstring：three 相机视线
    沿 -Z，CameraView 相机系 +z 沿光轴，需翻转 π 对齐）。对任意点，结果必须是
    camera.to_camera 结果经 Rx(π) 翻转（y/z 取反）——这是 Python↔JS 视图矩阵
    约定的 Python 侧防线（渲染与投影同源，像素方向一致）。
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


def test_capture_payload_as_evaluate_args_serializes_fields() -> None:
    """CapturePayload 序列化即 page.evaluate 实参（契约单一来源，字段直传 JS）。"""
    payload = CapturePayload(
        view={"k": 1},
        width=3072,
        height=2048,
        fx=1.0,
        fy=1.0,
        cx=1536.0,
        cy=1024.0,
        view_matrix=[float(i) for i in range(16)],
    )
    args = payload.as_evaluate_args()
    assert args == {
        "view": {"k": 1},
        "width": 3072,
        "height": 2048,
        "fx": 1.0,
        "fy": 1.0,
        "cx": 1536.0,
        "cy": 1024.0,
        "view_matrix": [float(i) for i in range(16)],
        # 环境光档预设 id（#795 双光源模型）：缺省 None = 出图页保持当前档
        "lighting": None,
        # 腕部光开关（#795：DO_00 协议为源）：缺省 None = 出图页保持当前开关
        "wrist_light": None,
        # 表面材质映射（#752 PR-3）：缺省 None = 出图页保持当前材质
        "materials": None,
        # 镜头畸变五系数（#795）：缺省 None = 无畸变（出图页跳过后处理 pass）
        "distortion": None,
        # 出图引擎（拟真渲染）：缺省 None/"raster" = 光栅；"pathtrace" = 路径追踪
        "engine": None,
        # 路径追踪采样数：缺省 None = JS 侧默认
        "pt_samples": None,
    }
    assert replace(payload, lighting="dim").as_evaluate_args()["lighting"] == "dim"
    assert replace(payload, wrist_light=False).as_evaluate_args()["wrist_light"] is False
    # 表面材质映射随载荷进 evaluate 实参（{surface: 档案名} 原样直传 JS）
    assert replace(payload, materials={"table": "white_paper"}).as_evaluate_args()["materials"] == {
        "table": "white_paper"
    }
    # 畸变五系数随载荷全量直传（OpenCV 次序 (k1,k2,p1,p2,k3)，GLSL 同源）
    assert replace(payload, distortion=(-0.2, 0.05, 0.001, -0.002, 0.01)).as_evaluate_args()["distortion"] == (
        -0.2,
        0.05,
        0.001,
        -0.002,
        0.01,
    )


def test_webgl_renderer_accepts_and_switches_distortion(monkeypatch) -> None:
    """非零畸变（#795 GLSL 后处理）：构造不再拒绝，distortion 属性读回 camera 系数；
    set_distortion 切换运行态（下次出图经载荷全量直传），非 5 元素抛 ValueError
    （校验单一来源 = camera.validate_distortion，与 VirtualCamera 构造同口径）。

    本文件定位「L0 无浏览器可跑」：#795 删掉构造期「非零畸变提前拒绝」后，
    WebGLRenderer 构造会触发真 HeadlessBrowser（依赖 playwright）。这里用假浏览器
    替身只伪造浏览器 I/O（render_testkit「fake 只伪造 I/O」同款），不装 playwright
    的环境（CI 无 --extra webgl）也能跑（#821 CI 红修复）。"""

    class _FakeBrowser:
        def __init__(self, page_url, timeout_ms=10_000):
            self._page_url = page_url
            self._timeout_ms = timeout_ms

    monkeypatch.setattr("simulator.render.webgl.renderer.HeadlessBrowser", _FakeBrowser)
    camera = VirtualCamera(distortion=(-0.1, 0.0, 0.0, 0.0, 0.0))
    renderer = WebGLRenderer(camera=camera, page_url=lambda: "http://127.0.0.1:1")
    assert renderer.distortion == (-0.1, 0.0, 0.0, 0.0, 0.0)
    renderer.set_distortion((0.2, 0.0, 0.001, 0.0, 0.0))
    assert renderer.distortion == (0.2, 0.0, 0.001, 0.0, 0.0)
    with pytest.raises(ValueError, match="5"):
        renderer.set_distortion((0.1, 0.2))
