"""OptiX 生产渲染 sidecar wheel（#924 / ADR 0025）。

公开 API：`NativeRenderer`、`probe_runtime()`、`get_profile()` 与
`simulator_optix.desc` 的描述值对象；不公开 `_native` 内部结构。
`_native` 延迟导入（首个 NativeRenderer/probe_runtime 调用时才加载），
导入本包不读取 `CUDA_PATH`、不调用 `os.add_dll_directory()`——CUDA runtime
已静态链接进扩展，运行期只依赖 NVIDIA 驱动（nvcuda.dll + 驱动自带的
optix.64.dll）。
"""

from __future__ import annotations

from importlib import import_module

from simulator_optix.desc import (
    AreaLightDesc,
    CameraDesc,
    FrameDesc,
    InstanceDesc,
    MaterialDesc,
    MeshDesc,
    RenderResult,
    StaticSceneDesc,
    TextureDesc,
)
from simulator_optix.profiles import PROFILES, RenderProfile, get_profile

__all__ = [
    "PROFILES",
    "AreaLightDesc",
    "CameraDesc",
    "FrameDesc",
    "InstanceDesc",
    "MaterialDesc",
    "MeshDesc",
    "NativeRenderer",
    "RenderProfile",
    "RenderResult",
    "StaticSceneDesc",
    "TextureDesc",
    "get_profile",
    "probe_runtime",
]

__version__ = "0.0.0+source"  # 实际版本随仓库 Git/VCS（wheel 构建时由 setuptools-scm 注入）


def _load_native():
    return import_module("simulator_optix._native")


def probe_runtime() -> dict:
    """探测 CUDA driver/runtime 与 GPU 架构能力（结构化返回，不创建 renderer）。

    返回键：available / gpu / cuda_runtime / cuda_driver_api /
    compute_capability / optix / reason（不可用时非空）。
    """
    return dict(_load_native().probe_runtime())


class NativeRenderer:
    """四档命名档 native 渲染器（深模块门面：结构校验在 desc 值对象，重活在 `_native`）。

    生命周期：`prepare(scene)` -> `render_frame(frame)` 循环 -> `close()`（幂等；
    close 后 prepare/render_frame 明确报错，须新建实例）。档位经 `get_profile`
    解析（未知名 ValueError），native 侧只吃数值，无第二套档位表。
    """

    def __init__(self, profile: str = "quality") -> None:
        self._profile = get_profile(profile)
        self._scene: StaticSceneDesc | None = None
        # 纹理指纹表 {texture_id: fingerprint}（#955）：只把指纹变化项下发 native，
        # native 成功后才提交——失败不提交，下一帧重发；prepare/re-prepare 清空，
        # 首帧必须重新同步全部已声明纹理
        self._texture_fingerprints: dict[str, str] = {}
        self._closed = False
        self._renderer = _load_native().NativeRenderer(
            self._profile.width,
            self._profile.height,
            self._profile.output_width,
            self._profile.output_height,
            self._profile.samples,
        )

    @property
    def profile(self) -> RenderProfile:
        return self._profile

    @property
    def output_width(self) -> int:
        return self._renderer.output_width

    @property
    def output_height(self) -> int:
        return self._renderer.output_height

    def prepare(self, scene: StaticSceneDesc) -> None:
        """构建唯一网格 GAS 与材质 SBT（可重复调用替换场景）。

        re-prepare 释放全部旧纹理资源 → 指纹表清空，调用方须重新
        update_textures 同步全部已声明纹理后再 render_frame。
        """
        if self._closed:
            raise RuntimeError("NativeRenderer 已 close，不能再 prepare（幂等关闭后须新建实例）")
        if not isinstance(scene, StaticSceneDesc):
            raise ValueError(f"prepare 只接受 StaticSceneDesc，得到 {type(scene).__name__}")
        self._renderer.prepare(scene.mesh_payload(), scene.material_payload())
        self._scene = scene
        self._texture_fingerprints = {}

    def update_textures(self, textures: tuple[TextureDesc, ...]) -> None:
        """增量同步纹理像素（#955）：只下发指纹变化项，native 成功后才提交指纹。

        必须先 prepare（纹理 id 在材质目录内声明）；close 后报错（含零变化项
        调用——不做静默直通）。
        """
        if self._closed:
            raise RuntimeError("NativeRenderer 已 close，不能再 update_textures（幂等关闭后须新建实例）")
        if self._scene is None:
            raise RuntimeError("必须先 prepare 静态场景，才能 update_textures")
        declared = set(self._scene.declared_texture_ids())
        changed = []
        for texture in textures:
            if not isinstance(texture, TextureDesc):
                raise ValueError(f"update_textures 只接受 TextureDesc，得到 {type(texture).__name__}")
            if texture.id not in declared:
                raise ValueError(f"纹理 id {texture.id!r} 未在静态场景材质目录内声明（已声明：{sorted(declared)}）")
            if self._texture_fingerprints.get(texture.id) != texture.fingerprint:
                changed.append((texture.id, texture.width, texture.height, texture.rgb8, texture.fingerprint))
        if changed:
            self._renderer.update_textures(changed)
            for texture_id, _, _, _, fingerprint in changed:
                self._texture_fingerprints[texture_id] = fingerprint

    def render_frame(self, frame: FrameDesc) -> RenderResult:
        """渲染一帧，返回 RenderResult(BGR uint8 图像, 分段耗时 ms)。"""
        if self._closed:
            raise RuntimeError("NativeRenderer 已 close，不能再渲染（幂等关闭后须新建实例）")
        if not isinstance(frame, FrameDesc):
            raise ValueError(f"render_frame 只接受 FrameDesc，得到 {type(frame).__name__}")
        if self._scene is None:
            raise RuntimeError("必须先 prepare 静态场景，才能 render_frame")
        missing = [
            texture_id
            for texture_id in self._scene.declared_texture_ids()
            if texture_id not in self._texture_fingerprints
        ]
        if missing:
            raise RuntimeError(f"已声明纹理尚未上传像素（不能用 diffuse 代替）: {missing}——先 update_textures")
        image, timings = self._renderer.render_frame(**frame.native_payload(self._scene))
        return RenderResult(image=image, timings_ms=timings)

    def close(self) -> None:
        """幂等关闭 native 资源。"""
        self._closed = True
        self._renderer.close()

    def cold_start_timings(self) -> dict:
        """构造与首次 prepare 的分段冷启动耗时（ms）。"""
        return self._renderer.cold_start_timings()

    def environment(self) -> dict:
        """构建环境报告（OptiX/CUDA/driver/GPU/sm/MSVC/NIS）。"""
        return self._renderer.environment()
