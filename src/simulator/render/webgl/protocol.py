"""WebGL 出图协议：Python↔JS 契约单一来源（issue #752；#923 改造）。

`CapturePayload` 是一次出图请求的数据契约——字段序列化即 `page.evaluate` 实参
（浏览器端 `window.__capture(payload)` 直接消费，见 web/static/scene/index.js）。
#923 起经 `CapturePayload.from_snapshot()` 从不可变 `RenderSnapshot` 组装：光照
（active 预设完整定义 + 阴影/PT 参数）、腕部光参数与开关、材质完整档案、畸变
系数全部直传——出图页 JS 不存任何渲染参数状态，幂等消费全量载荷。

投影数学单一来源保留在 render/camera.py（VirtualCamera/project_camera 含畸变
语义；非零畸变经 #795 的 GLSL 后处理 pass 应用，GLSL 与 project_camera 同一数学
模型）；view_matrix 组装亦在 camera.py（view_matrix_from_camera_view，#923 迁入
——全仓库唯一矩阵组装），本模块只做快照字段 → JSON 的映射。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulator.render.snapshot import RenderSnapshot


@dataclass(frozen=True)
class CapturePayload:
    """一次出图请求（Python→JS 契约；字段序列化即 page.evaluate 实参）。

    view 为 WorldRenderSnapshot.as_view_dict()（几何+位姿单一数据源，ADR 0019）；
    相机参数来自 CameraFrame（fx/fy/cx/cy 内参直传 + view_matrix 4×4 列主序
    world→camera，JS 侧不做内参推导）。lighting 为 active 预设完整定义 + 阴影/
    PT 参数（snake_case 键与 simulator.yaml lighting 节一致）；wrist 为腕部光
    参数定义、wrist_light 为开关（DO_00 协议为源）；materials 为 {surface:
    完整材质档案}（JS 不再运行时 fetch）；distortion 为镜头畸变五系数（None/全零
    = 无畸变，出图页跳过畸变后处理 pass）。engine/pt_samples 为 WebGL 引擎模式
    与路径追踪采样数。
    """

    view: dict  # WorldRenderSnapshot.as_view_dict()
    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float
    view_matrix: list[float]  # 4×4 列主序，world→camera
    lighting: dict  # {preset: {...}, shadow: {...}, pathtrace: {...}}
    wrist: dict  # 腕部光参数定义
    wrist_light: bool  # 腕部光开关（DO_00 协议为源）
    materials: dict[str, dict]  # {surface: 完整材质档案 payload}
    # 镜头畸变五系数 (k1,k2,p1,p2,k3)，None/全零 = 无畸变（#795 shader 后处理）
    distortion: tuple[float, float, float, float, float] | None
    # 出图引擎模式：None/"raster" = 光栅直出；"pathtrace" = 路径追踪（scene/pathtrace/）
    engine: str | None = None
    # 路径追踪采样数（只随 engine="pathtrace" 消费，None 由 JS 取默认 16）
    pt_samples: int | None = None

    @classmethod
    def from_snapshot(cls, snapshot: RenderSnapshot, engine: str | None, pt_samples: int | None) -> CapturePayload:
        """从不可变 RenderSnapshot 组装出图载荷（WebGLRenderer 不手工拆字段）。

        光照/腕部光/材质/畸变全部来自快照（渲染参数唯一运行态 = RenderState，
        本函数是 snapshot → payload 的唯一映射点）。
        """
        camera = snapshot.camera
        return cls(
            view=snapshot.world.as_view_dict(),
            width=camera.width,
            height=camera.height,
            fx=camera.fx,
            fy=camera.fy,
            cx=camera.cx,
            cy=camera.cy,
            view_matrix=list(camera.view_matrix),
            lighting=snapshot.lighting_payload(),
            wrist=snapshot.lighting.payload()["wrist"],
            wrist_light=snapshot.wrist_light,
            materials={surface: profile.payload() for surface, profile in snapshot.materials.items()},
            distortion=snapshot.distortion,
            engine=engine,
            pt_samples=pt_samples,
        )

    def as_evaluate_args(self) -> dict:
        """page.evaluate 实参：字段序列化即契约（asdict 展平 dataclass）。"""
        return asdict(self)
