# SPDX-License-Identifier: Apache-2.0
"""渲染快照值对象（#923 / ADR 0025：一次 CAPTURE 的不可变帧描述）。

`RenderSnapshot` 在帧请求开始时由 `RenderState.snapshot()` 原子生成（持有渲染
状态锁期间读世界，返回前释放全部锁）；一帧的全部采样与后处理（WebGL/OptiX
adapter）只消费该快照——渲染期间不持有可变世界引用（ADR 0025 决策 4）。

三层值对象职责（只描述结构，不做 I/O、配置加载或 adapter 选择）：
- `WorldRenderSnapshot`：世界几何、实例 3D 位姿、工具头/任务卡和几何尺寸
  （引擎真值的冻结读数，`as_view_dict()` 产出与 `SimWorld.panel_view()` 相同
  结构的面板视图载荷——序列化单一实现，无第二套几何/位姿组装）；
- `CameraFrame`：一帧的相机参数（输出尺寸、内参、view matrix 及 native 所需
  eye/u/v/w 基向量——OptiX 光线生成的相机约定，PR-C 消费）；
- `CardTextureSnapshot`（render/card_texture.py）：任务卡的规范化 sRGB RGB8
  像素与像素指纹（渲染真值；原始上传字节不进快照）；
- `RenderSnapshot`：world + camera + lighting + wrist_light + materials +
  distortion + card_textures 的冻结帧描述（光照/材质为完整定义直传，adapter
  不再查表；任务卡内容只经 card_textures——world.task_cards[*].image_bytes
  在快照组装完成时已清为 None，原始编码字节不构成第二条渲染路径，#960）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from robot_protocol.pose import RobotPose
from simulator.world.spring import SUCTION_TIP_RADIUS

if TYPE_CHECKING:  # 值对象只做类型标注，运行时零依赖（避免 mount→camera→snapshot 环）
    from simulator.config.mount import LightingDefinition
    from simulator.render.card_texture import CardTextureSnapshot
    from simulator.render.materials import MaterialProfile
    from simulator.render.textures import TextureMap


@dataclass(frozen=True, slots=True)
class SurfaceTextureBinding:
    """表面材质到规范 map 的引用及物理 UV repeat。"""

    surface: str
    map_ids: tuple[str, ...]
    repeat_u: float
    repeat_v: float


@dataclass(frozen=True)
class ToolheadSnapshot:
    """工具头冻结读数（引擎真值 + 安装参数；_toolhead_dict 的值形态）。"""

    flange: RobotPose
    camera: tuple[float, float, float, float, float, float]  # dx,dy,dz,rx,ry,rz（法兰局部系）
    suction_mount: tuple[float, float, float]  # 吸盘安装点（法兰局部系）
    suction_axis: tuple[float, float, float]  # 吸盘轴单位向量（法兰局部系）
    suction_rest_length: float
    tip_base: tuple[float, float, float]  # 当前解算吸嘴尖（基坐标系）
    holding: str | None  # 持有方块颜色 id
    light_on: bool  # 腕部光开关（DO_00 协议唯一写入源）
    pump_on: bool


@dataclass(frozen=True)
class BlockSnapshot:
    """方块冻结读数：局部系 x/y/yaw + 状态 + 边长（#1421 per-block）+ 高度（#1422
    per-block，默认 = 该色边长）+ 基系 3D 位姿（含翻倒姿态）。"""

    color: str
    x: float
    y: float
    yaw: float
    state: str
    edge: float  # 边长（米，按色；六色 0.03、青/粉/棕 0.028）
    height: float  # 高度（米，#1422：默认 = 该块 edge；双端渲染与数值展示按块消费）
    pose3d: tuple[float, float, float, float, float, float, float]  # x,y,z,qw,qx,qy,qz（基系）


@dataclass(frozen=True)
class TraySnapshot:
    """托盘冻结读数：局部系位姿 + 槽位表 + 基系 3D 位姿。"""

    x: float
    y: float
    yaw: float
    pitch_x: float
    pitch_y: float
    slots: tuple[tuple[str, float, float], ...]  # (槽色 id, 局部系 x, y)
    pose3d: tuple[float, float, float, float, float, float, float]


@dataclass(frozen=True)
class CardSnapshot:
    """任务卡冻结读数：局部系位姿 + 基系坐标 + 卡面高度 + 原始图片字节。

    `image_bytes` 仅供 `SimWorld._assemble_render_snapshot()` 在世界锁内冻结
    （同帧位姿与卡片内容同锁读取，#960）；`RenderState.snapshot()` 解码出
    `card_textures` 后必须把它清回 None——最终交给 renderer 的快照不携带原始
    编码字节。`as_view_dict()` 不序列化该字段（面板/出图视图本就不内嵌卡图）。
    """

    slot_index: int
    x: float
    y: float
    yaw: float
    base_x: float
    base_y: float
    base_yaw: float
    z: float
    image_bytes: bytes | None = None


@dataclass(frozen=True)
class GeometrySnapshot:
    """几何尺寸单一事实源（实体/模块常量的冻结快照，前端不再复制常量表）。

    方块尺寸不再在此（#1421 per-block edge / #1422 per-block height：
    BlockSnapshot.edge / BlockSnapshot.height 携带，前端按块取用）。
    """

    table_half_extent: float
    plate_half_x: float
    plate_half_y: float
    plate_thickness: float
    card_half_x: float
    card_half_y: float
    card_z: float
    slot_patch_half: float


@dataclass(frozen=True)
class WorldRenderSnapshot:
    """世界冻结读数（`SimWorld.render_snapshot()` 在世界锁内一次组装）。"""

    workbench: tuple[float, float, float, bool]  # x, y, yaw, locked
    toolhead: ToolheadSnapshot
    blocks: tuple[BlockSnapshot, ...]
    tray: TraySnapshot
    task_cards: tuple[CardSnapshot, ...]
    geometry: GeometrySnapshot

    def as_view_dict(self) -> dict:
        """序列化为面板视图载荷（与 panel_view() 契约逐字段一致，唯一实现）。

        消费方：WebGL CapturePayload.view（出图页 applyView）与
        `SimWorld.panel_view()`（面板 GET /api/panel/view）——同一序列化，不保留
        第二套几何/位姿组装（#923）。
        """
        toolhead = self.toolhead
        flange = toolhead.flange
        return {
            "base_origin": {"x": 0.0, "y": 0.0, "z": 0.0},
            "workbench": {
                "x": self.workbench[0],
                "y": self.workbench[1],
                "yaw": self.workbench[2],
                "locked": self.workbench[3],
            },
            "toolhead": {
                "flange": {
                    "x": flange.x,
                    "y": flange.y,
                    "z": flange.z,
                    "qw": flange.qw,
                    "qx": flange.qx,
                    "qy": flange.qy,
                    "qz": flange.qz,
                },
                "camera": {
                    "dx": toolhead.camera[0],
                    "dy": toolhead.camera[1],
                    "dz": toolhead.camera[2],
                    "rx": toolhead.camera[3],
                    "ry": toolhead.camera[4],
                    "rz": toolhead.camera[5],
                },
                "suction": {
                    "mount": list(toolhead.suction_mount),
                    "axis": list(toolhead.suction_axis),
                    "rest_length": toolhead.suction_rest_length,
                    "tip_radius": SUCTION_TIP_RADIUS,
                    "tip_base": list(toolhead.tip_base),
                },
                "holding": toolhead.holding,
                "light_on": toolhead.light_on,
                "pump_on": toolhead.pump_on,
            },
            "blocks": [
                {
                    "color": block.color,
                    "x": block.x,
                    "y": block.y,
                    "yaw": block.yaw,
                    "state": block.state,
                    "edge": block.edge,
                    "height": block.height,  # 高度 per-block 携带（#1422）
                    "pose3d": {
                        "x": block.pose3d[0],
                        "y": block.pose3d[1],
                        "z": block.pose3d[2],
                        "qw": block.pose3d[3],
                        "qx": block.pose3d[4],
                        "qy": block.pose3d[5],
                        "qz": block.pose3d[6],
                    },
                }
                for block in self.blocks
            ],
            "tray": {
                "x": self.tray.x,
                "y": self.tray.y,
                "yaw": self.tray.yaw,
                "slot_pitch": self.tray.pitch_x,
                "slot_pitch_y": self.tray.pitch_y,
                "slots": [{"color": color, "x": xy[0], "y": xy[1]} for color, *xy in self.tray.slots],
                "pose3d": {
                    "x": self.tray.pose3d[0],
                    "y": self.tray.pose3d[1],
                    "z": self.tray.pose3d[2],
                    "qw": self.tray.pose3d[3],
                    "qx": self.tray.pose3d[4],
                    "qy": self.tray.pose3d[5],
                    "qz": self.tray.pose3d[6],
                },
            },
            "task_cards": [
                {
                    # 卡片原始字节（image_bytes）不序列化进视图（#960：面板/出图
                    # 视图不内嵌卡图；渲染内容走 RenderSnapshot.card_textures）
                    "slot_index": card.slot_index,
                    "x": card.x,
                    "y": card.y,
                    "yaw": card.yaw,
                    "base_x": card.base_x,
                    "base_y": card.base_y,
                    "base_yaw": card.base_yaw,
                    "z": card.z,
                }
                for card in self.task_cards
            ],
            "geometry": {
                "table_half_extent": self.geometry.table_half_extent,
                "plate_half_x": self.geometry.plate_half_x,
                "plate_half_y": self.geometry.plate_half_y,
                "plate_thickness": self.geometry.plate_thickness,
                "card_half_x": self.geometry.card_half_x,
                "card_half_y": self.geometry.card_half_y,
                "card_z": self.geometry.card_z,
                "slot_patch_half": self.geometry.slot_patch_half,
            },
        }


@dataclass(frozen=True)
class CameraFrame:
    """一帧的相机参数（VirtualCamera.frame_from_world_snapshot 产出）。

    view_matrix 为 4×4 列主序 world→camera（OpenGL 约定，与 three.Matrix4 布局
    一致）；eye/u/v/w 为基坐标系相机光心与三轴基向量（u/v 像素行/列方向、w 沿
    光轴）——OptiX native 光线生成所需（PR-C 消费），WebGL 只消费 view_matrix。
    """

    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float
    view_matrix: tuple[float, ...]
    eye: tuple[float, float, float]
    u: tuple[float, float, float]
    v: tuple[float, float, float]
    w: tuple[float, float, float]


@dataclass(frozen=True)
class RenderSnapshot:
    """一次 CAPTURE 的不可变帧描述（RenderState.snapshot 原子产出）。

    lighting 为完整光照定义（含 wrist 参数）、active_lighting 为当前环境档 id；
    wrist_light 为腕部光开关（真值 = world.toolhead.light_on，DO_00 协议为源）；
    materials 为每个 surface 的完整已校验档案；distortion 为镜头畸变五系数；
    tray_line_width 为托盘框线打印纹线宽（米，#1350 面板可调——WebGL decal
    栅格化与 OptiX 环条几何两端同消费本字段）；
    exposure 为通光量（线性域曝光增益，#1414 面板可调，默认 1.0 与现状逐位
    一致——WebGL tone map uniform 与 OptiX 后处理内核在 Neutral 曲线前乘）；
    grain 为出图颗粒幅度（线性域均匀亮度噪声 ±，#1419 面板可调，默认 0.012
    对齐真机实测——WebGL finish pass 与 OptiX 后处理内核在 tone map 后线性域
    同点加噪，0 = 关闭颗粒像素级直通）；
    card_textures 为任务卡规范化纹理（按 slot_index 升序、槽位唯一，#960——
    adapter 只从这里读卡片内容，不消费原始编码字节）。
    adapter（WebGL/OptiX）只消费本对象，不持有可变世界引用或各自状态副本。
    """

    world: WorldRenderSnapshot
    camera: CameraFrame
    lighting: LightingDefinition
    active_lighting: str
    wrist_light: bool
    materials: Mapping[str, MaterialProfile]
    distortion: tuple[float, float, float, float, float]
    tray_line_width: float
    exposure: float = (
        1.0  # 通光量（线性域曝光增益，#1414：WebGL tone map uniform 与 OptiX 后处理内核在 Neutral 曲线前乘）
    )
    # 出图颗粒幅度（线性域均匀亮度噪声 ±，#1419 面板可调，默认 0.012 对齐真机实测
    # ——WebGL finish pass uniform 与 OptiX 后处理内核在 tone map 后线性域同点加噪）
    grain: float = 0.012
    card_textures: tuple[CardTextureSnapshot, ...] = ()
    surface_textures: tuple[TextureMap, ...] = ()
    surface_texture_bindings: Mapping[str, SurfaceTextureBinding] = MappingProxyType({})

    def __post_init__(self) -> None:
        slots = [texture.slot_index for texture in self.card_textures]
        if slots != sorted(slots) or len(set(slots)) != len(slots):
            raise ValueError(f"card_textures 须按 slot_index 升序且槽位唯一: {slots}")
        if len({texture.id for texture in self.surface_textures}) != len(self.surface_textures):
            raise ValueError("surface_textures 的 id 必须唯一")

    def lighting_payload(self) -> dict:
        """出图光照载荷（active 预设完整定义 + 阴影/PT 参数；CapturePayload 消费）。"""
        payload = self.lighting.payload()
        payload["preset"] = payload["presets"][self.active_lighting]
        return payload
