"""WebGL 出图协议：Python↔JS 契约单一来源（issue #752）。

`CapturePayload` 是一次出图请求的数据契约——字段序列化即 `page.evaluate` 实参
（浏览器端 `window.__capture(payload)` 直接消费，见 web/static/scene/index.js）。
投影数学单一来源保留在 render/camera.py（VirtualCamera/project_camera 含畸变语义，
本 PR 首版 WebGL 路径不支持非零畸变，见 renderer.py）；本模块只负责把
`CameraView(center, rotation)` 组装成 JS 可消费的 view_matrix（4×4 列主序
world→camera，OpenGL 约定，与 three.Matrix4 布局一致），JS 侧不做内参推导。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from simulator.render.camera import CameraView


@dataclass(frozen=True)
class CapturePayload:
    """一次出图请求（Python→JS 契约；字段序列化即 page.evaluate 实参）。

    view 为 world.panel_view() 原样（几何+位姿单一数据源，ADR 0019）；fx/fy/cx/cy
    为 VirtualCamera 内参直传；view_matrix 为 4×4 列主序 world→camera（CameraView
    组装，见 view_matrix_from_camera_view）。lighting 为光影模式预设 id
    （#752 PR-2 / #747，预设表唯一数据源在 web/static/scene/lights.js），
    None = 出图页保持当前预设不变。materials 为表面材质映射 {surface: 材质档案名}
    （#752 PR-3 / #742，档案唯一数据源在仓库根 simulator_materials/*.json），
    None = 出图页保持当前材质不变。
    """

    view: dict  # world.panel_view() 原样
    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float
    view_matrix: list[float]  # 4×4 列主序，world→camera
    lighting: str | None = None  # 光影模式预设 id（lights.js LIGHTING_PRESETS 键）
    materials: dict[str, str] | None = None  # {surface: 材质档案名}（simulator_materials/<名>.json）

    def as_evaluate_args(self) -> dict:
        """page.evaluate 实参：字段序列化即契约（asdict 展平 dataclass）。"""
        return asdict(self)


def view_matrix_from_camera_view(view: CameraView) -> list[float]:
    """CameraView → 4×4 列主序 view matrix（world→camera，OpenGL 约定）。

    CameraView.rotation 语义为「基系向量 = rotation @ 相机系向量」（camera.py）：
    相机系 z 轴沿**光轴方向**（朝下相机 +z_cam 指基系 -Z）。而 three/WebGL 相机
    视线沿自身 **-Z**。若直接取 rotation 转置作为 view matrix，出图页相机视线会
    反转（视前方点 z 变正被近裁剪面剔除，场景不可见）。因此需把相机绕 x_cam 轴
    翻转 180°（R_T = R_C · Rx(π)，y/z 轴同时反转，det=+1 仍为刚体旋转）——该翻转
    同时使投影像素 v 方向与 camera.py 的 project_camera 完全一致（渲染与投影同源，
    test_protocol 单测锁定）。旋转部分取 R_T 的转置（基系→相机系），平移 =
    -R_T^T·center。列主序 16 元数组，与 three.Matrix4.fromArray 一致（JS 侧直设
    camera.matrixWorldInverse）。
    """
    # 相机系→基系；视线沿 +z_cam → three 相机视线沿 -z_T，绕 x_cam 翻转 π 对齐
    rot = view.rotation @ np.diag([1.0, -1.0, -1.0])
    rot_t = rot.T
    t = -(rot_t @ np.asarray(view.center, dtype=np.float64))
    return [
        float(rot_t[0, 0]),
        float(rot_t[1, 0]),
        float(rot_t[2, 0]),
        0.0,
        float(rot_t[0, 1]),
        float(rot_t[1, 1]),
        float(rot_t[2, 1]),
        0.0,
        float(rot_t[0, 2]),
        float(rot_t[1, 2]),
        float(rot_t[2, 2]),
        0.0,
        float(t[0]),
        float(t[1]),
        float(t[2]),
        1.0,
    ]
