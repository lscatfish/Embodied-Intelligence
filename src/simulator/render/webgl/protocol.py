# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图协议：Python↔JS 契约单一来源（issue #752；#923 改造；#960 任务卡纹理）。

`CapturePayload` 是一次出图请求的数据契约——字段序列化即 `page.evaluate` 实参
（浏览器端 `window.__capture({payload, texture_updates})` 直接消费，见
web/static/capture.js）。#923 起经 `CapturePayload.from_snapshot()` 从不可变
`RenderSnapshot` 组装：光照（active 预设完整定义 + 阴影/PT 参数）、腕部光参数与
开关、材质完整档案、畸变系数全部直传——出图页 JS 不存任何渲染参数状态，幂等消费
全量载荷。#960 起任务卡内容只以 `card_texture_refs`（槽位/尺寸/像素指纹）随载荷
下发；RGB 像素经内部 `CardTextureUpdate`（ref + base64 RGB，只供 WebGLRenderer →
HeadlessBrowser 资源同步，**不进** CapturePayload/as_evaluate_args 的常规字段）由
renderer 增量推送——fingerprint 未变的槽零重复传输。

投影数学单一来源保留在 render/camera.py（VirtualCamera/project_camera 含畸变
语义；非零畸变经 #795 的 GLSL 后处理 pass 应用，GLSL 与 project_camera 同一数学
模型）；view_matrix 组装亦在 camera.py（view_matrix_from_camera_view，#923 迁入
——全仓库唯一矩阵组装），本模块只做快照字段 → JSON 的映射。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulator.render.snapshot import RenderSnapshot


@dataclass(frozen=True)
class CardTextureRef:
    """任务卡纹理引用（轻量身份：槽位/尺寸/像素指纹，不含像素本体）。

    序列化进 CapturePayload.card_texture_refs——出图页按指纹比对本地缓存，缓存
    缺失或指纹不匹配必须抛错（不沿用旧卡面渲染，#960）。
    """

    slot_index: int
    width: int
    height: int
    fingerprint: str


@dataclass(frozen=True)
class CardTextureUpdate:
    """任务卡纹理增量（ref + base64 RGB8 字符串；renderer→浏览器资源同步专用）。

    内部传输对象：只经 `HeadlessBrowser.capture(payload, updates)` 与
    `window.__capture` 的 texture_updates 通道流转，不进 CapturePayload
    （as_evaluate_args 不展开本类型——每帧载荷只带 refs，不重复携带像素）。
    """

    ref: CardTextureRef
    rgb_b64: str

    def as_dict(self) -> dict:
        """序列化为 JS 消费结构（ref 字段展平 + base64 RGB）。"""
        return {**asdict(self.ref), "rgb_b64": self.rgb_b64}


@dataclass(frozen=True)
class SurfaceTextureRef:
    """表面程序纹理引用（资源身份与采样元数据，不含像素）。"""

    id: str
    family: str
    spec_version: str
    map_type: str
    width: int
    height: int
    encoding: str
    color_space: str
    channels: int
    fingerprint: str
    tile_size_m: float


@dataclass(frozen=True)
class SurfaceTextureUpdate:
    """表面程序纹理增量（ref + base64 像素）。"""

    ref: SurfaceTextureRef
    bytes_b64: str

    def as_dict(self) -> dict:
        return {**asdict(self.ref), "bytes_b64": self.bytes_b64}


@dataclass(frozen=True)
class CapturePayload:
    """一次出图请求（Python→JS 契约；字段序列化即 page.evaluate 实参）。

    view 为 WorldRenderSnapshot.as_view_dict()（几何+位姿单一数据源，ADR 0019）；
    相机参数来自 CameraFrame（fx/fy/cx/cy 内参直传 + view_matrix 4×4 列主序
    world→camera，JS 侧不做内参推导）。lighting 为 active 预设完整定义 + 阴影/
    PT 参数（snake_case 键与 simulator.yaml lighting 节一致）；wrist 为腕部光
    参数定义、wrist_light 为开关（DO_00 协议为源）；materials 为 {surface:
    完整材质档案}（JS 不再运行时 fetch）；distortion 为镜头畸变五系数（None/全零
    = 无畸变，出图页跳过畸变后处理 pass）。exposure 为通光量（线性域曝光增益，
    tone map pass 在 Neutral 曲线前乘，#1414）。grain 为出图颗粒幅度（线性域
    均匀亮度噪声 ±，finish pass 在 tone map 后加噪，#1419）。card_texture_refs
    为任务卡纹理引用
    （按 slot 升序；像素本体经 texture_updates 增量通道下发，#960）。
    engine/pt_samples 为 WebGL 引擎模式与路径追踪采样数。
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
    # 托盘框线打印纹线宽（米，#1350 面板可调；出图页 decal 栅格化消费）
    tray_line_width: float
    # 通光量（线性域曝光增益，#1414 面板可调；tone map pass 在 Neutral 曲线前乘，
    # 默认 1.0 与现状逐位一致）
    exposure: float = 1.0
    # 出图颗粒幅度（线性域均匀亮度噪声 ±，#1419 面板可调；finish pass 在 tone map
    # 后线性域加噪，0 = 关闭颗粒像素级直通，默认对齐真机实测 0.012）
    grain: float = 0.012
    # 任务卡纹理引用（slot 升序；只携带身份不携带像素，#960）
    card_texture_refs: list[CardTextureRef] = field(default_factory=list)
    surface_texture_refs: list[SurfaceTextureRef] = field(default_factory=list)
    surface_texture_bindings: dict[str, dict] = field(default_factory=dict)
    # 出图引擎模式：None/"raster" = 光栅直出；"pathtrace" = 路径追踪（scene/pathtrace/）
    engine: str | None = None
    # 路径追踪采样数（只随 engine="pathtrace" 消费，None 由 JS 取默认 16）
    pt_samples: int | None = None

    @classmethod
    def from_snapshot(cls, snapshot: RenderSnapshot, engine: str | None, pt_samples: int | None) -> CapturePayload:
        """从不可变 RenderSnapshot 组装出图载荷（WebGLRenderer 不手工拆字段）。

        光照/腕部光/材质/畸变/任务卡纹理引用全部来自快照（渲染参数唯一运行态 =
        RenderState，本函数是 snapshot → payload 的唯一映射点）。card_texture_refs
        的升序/槽位唯一契约由 RenderSnapshot 构造期（__post_init__）在源头锁定，
        本函数不重复校验（评审 M2：单一实现）。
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
            tray_line_width=snapshot.tray_line_width,
            exposure=snapshot.exposure,
            grain=snapshot.grain,
            card_texture_refs=[
                CardTextureRef(
                    slot_index=texture.slot_index,
                    width=texture.width,
                    height=texture.height,
                    fingerprint=texture.fingerprint,
                )
                for texture in snapshot.card_textures
            ],
            surface_texture_refs=[
                SurfaceTextureRef(
                    id=texture.id,
                    family=texture.family,
                    spec_version=texture.spec_version,
                    map_type=texture.map_type,
                    width=texture.width,
                    height=texture.height,
                    encoding=texture.encoding,
                    color_space=texture.color_space,
                    channels=texture.channels,
                    fingerprint=texture.fingerprint,
                    tile_size_m=texture.tile_size_m,
                )
                for texture in snapshot.surface_textures
            ],
            surface_texture_bindings={
                surface: {
                    "map_ids": list(binding.map_ids),
                    "repeat_u": binding.repeat_u,
                    "repeat_v": binding.repeat_v,
                }
                for surface, binding in snapshot.surface_texture_bindings.items()
            },
            engine=engine,
            pt_samples=pt_samples,
        )

    def as_evaluate_args(self) -> dict:
        """page.evaluate 实参：字段序列化即契约（asdict 展平 dataclass）。

        card_texture_refs 里的 CardTextureRef 一并展平为 dict（JS 按字段名消费）；
        像素本体（CardTextureUpdate）不在此通道——经 renderer 的 texture_updates
        增量下发。
        """
        return asdict(self)
