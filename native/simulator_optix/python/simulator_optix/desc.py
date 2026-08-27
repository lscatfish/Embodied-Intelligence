"""静态场景与逐帧描述值对象（#924：native 渲染契约的 Python 侧形态）。

全部为冻结值对象 + 构造期校验（不依赖 `_native`，普通无 GPU 环境可测）：
- `StaticSceneDesc`：prepare 输入——唯一网格（三角面汤）+ 材质目录；
- `FrameDesc`：render_frame 输入——实例（网格/材质 id + 3x4 transform）、
  相机（eye/u/v/w 基向量，与 PR-A CameraFrame 约定一致）、解析光、环境天空。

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
]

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
    """唯一网格：三角面汤顶点（每顶点 3 个浮点，至少 1 个三角形）。"""

    id: str
    vertices: tuple[Vec3, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"网格 id 必须是非空字符串，得到 {self.id!r}")
        if len(self.vertices) < 3:
            raise ValueError(f"网格 {self.id!r} 至少包含 1 个三角形（3 个顶点），得到 {len(self.vertices)} 个顶点")
        for index, vertex in enumerate(self.vertices):
            if len(vertex) != 3 or not all(math.isfinite(component) for component in vertex):
                raise ValueError(f"网格 {self.id!r} 第 {index} 个顶点必须是 3 个有限浮点数，得到 {vertex!r}")

    def native_payload(self) -> tuple[str, tuple[float, ...]]:
        """展平为 (id, 浮点序列)。"""
        return self.id, tuple(component for vertex in self.vertices for component in vertex)


@dataclass(frozen=True, slots=True)
class MaterialDesc:
    """一档材质：线性漫反射反照率（路径追踪内核当前唯一材质参数）。"""

    id: str
    diffuse: Vec3

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError(f"材质 id 必须是非空字符串，得到 {self.id!r}")
        _validate_vec3(self.diffuse, f"材质 {self.id!r} 的 diffuse")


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

    def mesh_payload(self) -> tuple[tuple[str, tuple[float, ...]], ...]:
        return tuple(mesh.native_payload() for mesh in self.meshes)

    def material_payload(self) -> tuple[tuple[str, Vec3], ...]:
        return tuple((material.id, material.diffuse) for material in self.materials)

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
    """render_frame 输入：实例表 + 相机 + 主面光 + 腕部光 + 环境天空渐变。"""

    instances: tuple[InstanceDesc, ...]
    camera: CameraDesc
    key_light: AreaLightDesc
    wrist_position: Vec3
    wrist_emission: Vec3
    wrist_on: bool
    environment_bottom: Vec3
    environment_top: Vec3

    def __post_init__(self) -> None:
        if not self.instances:
            raise ValueError("逐帧描述至少包含一个实例")
        if not isinstance(self.wrist_on, bool):
            raise ValueError(f"wrist_on 必须是布尔值，得到 {self.wrist_on!r}")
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
        }
