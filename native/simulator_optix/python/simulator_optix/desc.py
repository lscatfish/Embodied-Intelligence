# SPDX-License-Identifier: Apache-2.0
"""静态场景与逐帧描述值对象（#924：native 渲染契约的 Python 侧形态）。

全部为冻结值对象 + 构造期校验（不依赖 `_native`，普通无 GPU 环境可测）：
- `StaticSceneDesc`：prepare 输入——唯一网格（三角面汤 + 可选 UV）+ 材质目录
  （材质可声明 texture_id 绑定，像素不烘焙进场景，#955）；
- `TextureDesc`：纹理像素描述（update_textures 输入，sRGB RGB8 + 指纹，#955）；
- `FrameDesc`：render_frame 输入——实例（网格/材质 id + 3x4 transform）、
  相机（eye/u/v/w 基向量，与 PR-A CameraFrame 约定一致）、解析光、环境天空、
  通光量（#1414 曝光增益，tone mapping 前乘）。
  不携带纹理像素（避免每帧复制；纹理经 `NativeRenderer.update_textures` 独立
  资源同步，调用顺序由 adapter 在同一 render 流程内保证）。

native_payload() 把 id 解析为索引并产出 `_native` 调用的关键字载荷；
id 不在静态场景内直接 ValueError（错误在 Python 侧暴露，不做 native 往返）。
PR-C 的 `params.py` 用本模块组装 snapshot -> desc 的转换，不得另起第二套结构。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType

__all__ = [
    "AreaLightDesc",
    "CameraDesc",
    "FrameDesc",
    "InstanceDesc",
    "MaterialDesc",
    "MeshDesc",
    "RenderResult",
    "StaticSceneDesc",
    "TextureDesc",
]

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]
Transform = tuple[float, float, float, float, float, float, float, float, float, float, float, float]


@dataclass(frozen=True, slots=True)
class RenderResult:
    """render_frame 返回：BGR uint8 图像（H, W, 3 ndarray）+ 分段耗时（ms）。"""

    image: object
    timings_ms: dict


def _validate_vec3(value: Vec3, label: str) -> None:
    if len(value) != 3 or not all(math.isfinite(component) for component in value):
        raise ValueError(f"{label} 必须是 3 个有限浮点数，得到 {value!r}")


@dataclass(frozen=True, slots=True)
class MeshDesc:
    """唯一网格：三角面汤顶点（每顶点 3 个浮点，至少 1 个三角形）+ 可选 UV。

    texcoords 非空时长度必须与顶点数一致且所有分量有限；无纹理网格允许 None
    （#955：quad UV 方向与 Three.js PlaneGeometry 同约定，uv(0,0) = 局部左下）。
    """

    id: str
    vertices: tuple[Vec3, ...]
    texcoords: tuple[Vec2, ...] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"网格 id 必须是非空字符串，得到 {self.id!r}")
        if len(self.vertices) < 3:
            raise ValueError(f"网格 {self.id!r} 至少包含 1 个三角形（3 个顶点），得到 {len(self.vertices)} 个顶点")
        for index, vertex in enumerate(self.vertices):
            if len(vertex) != 3 or not all(math.isfinite(component) for component in vertex):
                raise ValueError(f"网格 {self.id!r} 第 {index} 个顶点必须是 3 个有限浮点数，得到 {vertex!r}")
        if self.texcoords is not None:
            if len(self.texcoords) != len(self.vertices):
                raise ValueError(
                    f"网格 {self.id!r} 的 texcoords 长度 {len(self.texcoords)} 必须与顶点数 {len(self.vertices)} 一致"
                )
            for index, texcoord in enumerate(self.texcoords):
                if len(texcoord) != 2 or not all(math.isfinite(component) for component in texcoord):
                    raise ValueError(f"网格 {self.id!r} 第 {index} 个 UV 必须是 2 个有限浮点数，得到 {texcoord!r}")

    def native_payload(self) -> tuple[str, tuple[float, ...], tuple[float, ...]]:
        """展平为 (id, 顶点浮点序列, UV 浮点序列)。"""
        flat_vertices = tuple(component for vertex in self.vertices for component in vertex)
        flat_texcoords = self.texcoords or ()
        return (
            self.id,
            flat_vertices,
            tuple(component for texcoord in flat_texcoords for component in texcoord),
        )


@dataclass(frozen=True, slots=True)
class MaterialDesc:
    """一档材质：线性反照率 + glTF metallic-roughness PBR 参数（#959）+ 可选纹理绑定。

    metalness/roughness/clearcoat/clearcoat_roughness 为 [0,1] 标量（无色彩空间，
    直传 native）。缺省组 (metalness=0, roughness=1, clearcoat=0) 是 Lambertian
    精确退化组——固定色/六色材质用它进入，直照路径与 PBR 前逐值一致（#948 防线）。
    texture_id 非空时引用 `update_textures` 独立同步的 TextureDesc（像素不烘焙
    进静态场景，#955）；None = 无纹理路径。
    """

    id: str
    diffuse: Vec3
    texture_id: str | None = None
    roughness_texture_id: str | None = None
    normal_texture_id: str | None = None
    metalness: float = 0.0
    roughness: float = 1.0
    clearcoat: float = 0.0
    clearcoat_roughness: float = 0.0
    repeat_u: float = 1.0
    repeat_v: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"材质 id 必须是非空字符串，得到 {self.id!r}")
        _validate_vec3(self.diffuse, f"材质 {self.id!r} 的 diffuse")
        for key in ("texture_id", "roughness_texture_id", "normal_texture_id"):
            value = getattr(self, key)
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"材质 {self.id!r} 的 {key} 必须是非空字符串或 None，得到 {value!r}")
        for key in ("metalness", "roughness", "clearcoat", "clearcoat_roughness"):
            value = getattr(self, key)
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= float(value) <= 1.0:
                raise ValueError(f"材质 {self.id!r} 的 {key} 必须是 [0,1] 内数值，得到 {value!r}")
        for key in ("repeat_u", "repeat_v"):
            value = getattr(self, key)
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(float(value)) or float(value) <= 0.0:
                raise ValueError(f"材质 {self.id!r} 的 {key} 必须是正数，得到 {value!r}")


@dataclass(frozen=True, slots=True)
class TextureDesc:
    """纹理像素描述（#955：update_textures 输入，与静态场景/逐帧解耦）。

    rgb8 为逐行紧密排列、RGB 通道、每通道 uint8、按 sRGB 样本解释（与
    CardTextureSnapshot 渲染真值同契约）；fingerprint 为 64 位十六进制资源身份
    （native 侧按指纹短路重复上传）。
    """

    id: str
    width: int
    height: int
    rgb8: bytes
    fingerprint: str
    map_type: str = "albedo"
    encoding: str = "RGB8"
    color_space: str = "srgb"
    channels: int = 3

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"纹理 id 必须是非空字符串，得到 {self.id!r}")
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"纹理 {self.id!r} 尺寸必须为正，得到 {self.width}×{self.height}")
        if self.map_type not in {"albedo", "roughness", "normal"}:
            raise ValueError(f"纹理 {self.id!r} 的 map_type 非法: {self.map_type!r}")
        if (self.encoding, self.channels) not in {("R8", 1), ("RGB8", 3)}:
            raise ValueError(f"纹理 {self.id!r} 的编码与通道不匹配")
        if self.color_space not in {"srgb", "linear"}:
            raise ValueError(f"纹理 {self.id!r} 的颜色空间非法: {self.color_space!r}")
        if not isinstance(self.rgb8, bytes) or len(self.rgb8) != self.width * self.height * self.channels:
            expected = self.width * self.height * self.channels
            raise ValueError(
                f"纹理 {self.id!r} 的 rgb8 长度必须等于 width*height*channels（{expected}），"
                f"得到 {len(self.rgb8) if isinstance(self.rgb8, bytes) else type(self.rgb8).__name__}"
            )
        if not isinstance(self.fingerprint, str) or len(self.fingerprint) != 64:
            raise ValueError(f"纹理 {self.id!r} 的 fingerprint 必须是 64 位十六进制串，得到 {self.fingerprint!r}")
        try:
            int(self.fingerprint, 16)
        except ValueError as exc:
            raise ValueError(
                f"纹理 {self.id!r} 的 fingerprint 必须是 64 位十六进制串，得到 {self.fingerprint!r}"
            ) from exc


@dataclass(frozen=True, slots=True)
class StaticSceneDesc:
    """prepare 输入：唯一网格表 + 材质目录（网格 id / 材质 id 各自唯一）。"""

    meshes: tuple[MeshDesc, ...]
    materials: tuple[MaterialDesc, ...]

    def __post_init__(self) -> None:
        if not self.meshes:
            raise ValueError("静态场景至少包含一个网格")
        if not self.materials:
            raise ValueError("静态场景至少包含一档材质")
        mesh_ids = [mesh.id for mesh in self.meshes]
        if len(set(mesh_ids)) != len(mesh_ids):
            raise ValueError(f"网格 id 重复：{mesh_ids}")
        material_ids = [material.id for material in self.materials]
        if len(set(material_ids)) != len(material_ids):
            raise ValueError(f"材质 id 重复：{material_ids}")

    def mesh_payload(self) -> tuple[tuple[str, tuple[float, ...], tuple[float, ...]], ...]:
        return tuple(mesh.native_payload() for mesh in self.meshes)

    def material_payload(self) -> tuple[tuple[str, Vec3, str, str, str, float, float, float, float, float, float], ...]:
        return tuple(
            (
                material.id,
                material.diffuse,
                material.texture_id or "",
                material.roughness_texture_id or "",
                material.normal_texture_id or "",
                float(material.metalness),
                float(material.roughness),
                float(material.clearcoat),
                float(material.clearcoat_roughness),
                float(material.repeat_u),
                float(material.repeat_v),
            )
            for material in self.materials
        )

    def declared_texture_ids(self) -> tuple[str, ...]:
        """材质目录声明的 texture_id（升序去重；像素经 update_textures 独立同步）。"""
        return tuple(
            sorted(
                {
                    texture_id
                    for material in self.materials
                    for texture_id in (material.texture_id, material.roughness_texture_id, material.normal_texture_id)
                    if texture_id is not None
                }
            )
        )

    def mesh_index(self) -> MappingProxyType:
        """网格 id -> 索引（只读）。"""
        return MappingProxyType({mesh.id: index for index, mesh in enumerate(self.meshes)})

    def material_index(self) -> MappingProxyType:
        """材质 id -> 索引（只读）。"""
        return MappingProxyType({material.id: index for index, material in enumerate(self.materials)})


@dataclass(frozen=True, slots=True)
class InstanceDesc:
    """一个实例：网格 id + 材质 id + 3x4 行主序 transform（OptixInstance 布局）。"""

    mesh: str
    material: str
    transform: Transform

    def __post_init__(self) -> None:
        if not isinstance(self.mesh, str) or not self.mesh:
            raise ValueError(f"实例 mesh 必须是非空字符串，得到 {self.mesh!r}")
        if not isinstance(self.material, str) or not self.material:
            raise ValueError(f"实例 material 必须是非空字符串，得到 {self.material!r}")
        if len(self.transform) != 12 or not all(math.isfinite(component) for component in self.transform):
            raise ValueError(
                f"实例（mesh={self.mesh!r}）的 transform 必须是 12 个有限浮点数（3x4 行主序），"
                f"得到长度 {len(self.transform)}"
            )


@dataclass(frozen=True, slots=True)
class CameraDesc:
    """相机基向量（eye + u/v/w；PR-A CameraFrame 的 native 约定直传）。"""

    eye: Vec3
    u: Vec3
    v: Vec3
    w: Vec3

    def __post_init__(self) -> None:
        _validate_vec3(self.eye, "相机 eye")
        _validate_vec3(self.u, "相机 u")
        _validate_vec3(self.v, "相机 v")
        _validate_vec3(self.w, "相机 w")


@dataclass(frozen=True, slots=True)
class AreaLightDesc:
    """解析面光源（主光的 PT 等效形态：矩形角点 + 两条边 + 法线 + 辐射量）。"""

    corner: Vec3
    edge_u: Vec3
    edge_v: Vec3
    normal: Vec3
    emission: Vec3

    def __post_init__(self) -> None:
        _validate_vec3(self.corner, "面光 corner")
        _validate_vec3(self.edge_u, "面光 edge_u")
        _validate_vec3(self.edge_v, "面光 edge_v")
        _validate_vec3(self.normal, "面光 normal")
        _validate_vec3(self.emission, "面光 emission")


@dataclass(frozen=True, slots=True)
class FrameDesc:
    """render_frame 输入：实例表 + 相机 + 主面光 + 腕部光 + 环境天空渐变 + 通光量
    + 出图颗粒。

    exposure（#1414）：线性域曝光增益，native 后处理在 Neutral tone mapping 曲线
    前乘（与 WebGL/JS tone_map_math 的 exposure 参数同语义）；默认 1.0 = 恒等
    直通。本字段只做结构校验（有限正数），面板量程政策 [0.25, 4.0] 归 src 侧
    config.mount.validate_exposure 单一实现（跨包不复制第二份量程）。

    grain（#1419）：出图颗粒幅度（线性域均匀亮度噪声 ±），native 后处理在最终
    内核（NIS/BGR，输出分辨率、量化前）把 sRGB 解码回线性域加噪再编码（与
    WebGL finish.js 同语义同点：tone map 后线性域加性亮度噪声、逐像素坐标哈希
    固定模式）；默认 0.0 = 关闭颗粒（像素级直通红线）。本字段只做结构校验
    （有限非负），面板量程政策 [0.0, 0.05] 归 src 侧 config.mount.validate_grain
    单一实现（跨包不复制第二份量程）。
    """

    instances: tuple[InstanceDesc, ...]
    camera: CameraDesc
    key_light: AreaLightDesc
    wrist_position: Vec3
    wrist_emission: Vec3
    wrist_on: bool
    environment_bottom: Vec3
    environment_top: Vec3
    exposure: float = 1.0
    grain: float = 0.0

    def __post_init__(self) -> None:
        if not self.instances:
            raise ValueError("逐帧描述至少包含一个实例")
        if not isinstance(self.wrist_on, bool):
            raise ValueError(f"wrist_on 必须是布尔值，得到 {self.wrist_on!r}")
        if isinstance(self.exposure, bool) or not isinstance(self.exposure, int | float):
            raise ValueError(f"exposure 必须是数值（线性增益倍数），得到 {self.exposure!r}")
        if not math.isfinite(float(self.exposure)) or float(self.exposure) <= 0.0:
            raise ValueError(f"exposure 必须是有限正数，得到 {self.exposure!r}")
        if isinstance(self.grain, bool) or not isinstance(self.grain, int | float):
            raise ValueError(f"grain 必须是数值（线性域幅度），得到 {self.grain!r}")
        if not math.isfinite(float(self.grain)) or float(self.grain) < 0.0:
            raise ValueError(f"grain 必须是有限非负数，得到 {self.grain!r}")
        _validate_vec3(self.wrist_position, "腕部光 wrist_position")
        _validate_vec3(self.wrist_emission, "腕部光 wrist_emission")
        _validate_vec3(self.environment_bottom, "环境天空 environment_bottom")
        _validate_vec3(self.environment_top, "环境天空 environment_top")

    def native_payload(self, scene: StaticSceneDesc) -> dict:
        """解析 id -> 索引，产出 `_native.NativeRenderer.render_frame` 关键字载荷。

        id 不在静态场景内直接 ValueError（此时尚未触碰 native）。
        """
        mesh_index = scene.mesh_index()
        material_index = scene.material_index()
        instances = []
        for instance in self.instances:
            if instance.mesh not in mesh_index:
                raise ValueError(f"实例引用未 prepare 的网格 id {instance.mesh!r}（场景网格：{list(mesh_index)}）")
            if instance.material not in material_index:
                raise ValueError(
                    f"实例引用未 prepare 的材质 id {instance.material!r}（场景材质：{list(material_index)}）"
                )
            instances.append((mesh_index[instance.mesh], material_index[instance.material], instance.transform))
        return {
            "instances": instances,
            "camera_eye": self.camera.eye,
            "camera_u": self.camera.u,
            "camera_v": self.camera.v,
            "camera_w": self.camera.w,
            "key_corner": self.key_light.corner,
            "key_edge_u": self.key_light.edge_u,
            "key_edge_v": self.key_light.edge_v,
            "key_normal": self.key_light.normal,
            "key_emission": self.key_light.emission,
            "wrist_position": self.wrist_position,
            "wrist_emission": self.wrist_emission,
            "wrist_on": self.wrist_on,
            "environment_bottom": self.environment_bottom,
            "environment_top": self.environment_top,
            "exposure": float(self.exposure),
            "grain": float(self.grain),
        }
