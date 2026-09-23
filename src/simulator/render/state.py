# SPDX-License-Identifier: Apache-2.0
"""渲染状态（#923 / ADR 0025：环境光档、材质档、镜头畸变、相机视场角与托盘框线
线宽的唯一运行态）。

Python 侧以单一 `RenderState` 持有渲染参数运行态（腕部光**开关**例外：真值 =
`SimWorld.toolhead.light_on`，DO_00 协议唯一写入源，本模块不复制开关状态）；每帧
`snapshot()` 从本状态与 `SimWorld` 原子生成不可变 `RenderSnapshot`，随即释放全部
锁——WebGL/OptiX 等 adapter 只消费快照，不各自保存可漂移副本（ADR 0025 决策 4）。

锁纪律：内部一把 `threading.RLock` 串行化运行态读-改-写与快照组装的**第一阶段**；
`snapshot()` 持有 state 锁期间调用 `world.render_snapshot()`（世界级锁）——锁序
固定 state lock → world state lock，全仓库唯一两锁交汇点在本方法，无反向路径
（世界写路径不取渲染状态锁），无死锁风险。第一阶段结束（世界读数/相机帧/材质
档案冻结完成、各锁已释放）后在**锁外**执行第二阶段：对冻结的
`CardSnapshot.image_bytes` 调 `CardTextureService.resolve()` 解码出规范化
`card_textures` 并把各 `image_bytes` 清为 None——任何解码/占位生成/哈希都不得
占用 state/world 锁（#960）。快照生成后立即返回，渲染期间世界继续运行（物理
ticker 不被慢速出图阻塞）。
"""

from __future__ import annotations

import threading
from dataclasses import replace
from types import MappingProxyType

from simulator.config.mount import (
    DEFAULT_CAMERA_FOV_DEG,
    DEFAULT_EXPOSURE,
    DEFAULT_GRAIN,
    LightingDefinition,
    validate_camera_fov,
    validate_exposure,
    validate_grain,
    validate_tray_line_width,
)
from simulator.render.camera import VirtualCamera, validate_distortion
from simulator.render.card_texture import CardTextureService
from simulator.render.materials import MaterialCatalog
from simulator.render.snapshot import RenderSnapshot, SurfaceTextureBinding
from simulator.render.textures import (
    BLOCK_PRINT_MOTTLE,
    SLOT_PRINT_MOTTLE,
    TextureMap,
    generate_surface_texture,
)
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld


class RenderStateView:
    """渲染状态冻结只读视图（`RenderState.view()` 产出，供面板 GET/回显）。

    与 CaptureService/renderer 无关——面板渲染路由与视图载荷从这里读当前档，
    不从任何 renderer 反查状态（#923：删「双 renderer 同步」分支后的唯一读点）。
    """

    def __init__(
        self,
        lighting: str,
        definition: LightingDefinition,
        materials: MappingProxyType,
        materials_payload: MappingProxyType,
        distortion: tuple[float, ...],
        tray_line_width: float,
        camera_fov_deg: float,
        exposure: float,
        grain: float,
    ) -> None:
        self._lighting = lighting
        self._definition = definition
        self._materials = materials
        self._materials_payload = materials_payload
        self._distortion = distortion
        self._tray_line_width = tray_line_width
        self._camera_fov_deg = camera_fov_deg
        self._exposure = exposure
        self._grain = grain

    @property
    def lighting(self) -> str:
        """当前环境光档预设 id。"""
        return self._lighting

    @property
    def definition(self) -> LightingDefinition:
        """完整光照定义（预设表/腕部光/阴影/PT 参数，冻结）。"""
        return self._definition

    @property
    def materials(self) -> MappingProxyType:
        """当前 {surface: 档案名} 映射（冻结副本）。"""
        return self._materials

    @property
    def distortion(self) -> tuple[float, float, float, float, float]:
        """当前镜头畸变五系数 (k1,k2,p1,p2,k3)。"""
        return self._distortion  # type: ignore[return-value]

    def distortion_payload(self) -> dict:
        """畸变五系数 → REST 载荷（键名与 yaml/GLSL 一致）。"""
        k1, k2, p1, p2, k3 = self._distortion
        return {"k1": k1, "k2": k2, "p1": p1, "p2": p2, "k3": k3}

    @property
    def tray_line_width(self) -> float:
        """当前托盘框线打印纹线宽（米，#1350 面板可调）。"""
        return self._tray_line_width

    def tray_line_width_payload(self) -> dict:
        """托盘框线线宽 → REST 载荷（键名与 simulator.yaml tray_print 节一致）。"""
        return {"ring_line_width": self._tray_line_width}

    @property
    def camera_fov_deg(self) -> float:
        """当前相机水平视场角（度，#1413 面板可调）。"""
        return self._camera_fov_deg

    def camera_fov_payload(self) -> dict:
        """相机水平视场角 → REST 载荷（键名与渲染档案 camera 节一致）。"""
        return {"horizontal_fov_deg": self._camera_fov_deg}

    @property
    def exposure(self) -> float:
        """当前通光量（线性域曝光增益，#1414 面板可调）。"""
        return self._exposure

    def exposure_payload(self) -> dict:
        """通光量 → REST 载荷（键名与渲染档案 camera 节一致）。"""
        return {"exposure": self._exposure}

    @property
    def grain(self) -> float:
        """当前出图颗粒幅度（线性域 ±，#1419 面板可调）。"""
        return self._grain

    def grain_payload(self) -> dict:
        """出图颗粒幅度 → REST 载荷（键名与渲染档案 camera 节一致）。"""
        return {"grain": self._grain}

    def materials_payload(self) -> dict[str, dict]:
        """当前激活材质 → {surface: 完整档案} 载荷（面板视图 materials 字段，JS
        applyMaterials 直接消费完整档案，不再运行时 fetch）。"""
        return {surface: profile for surface, profile in self._materials_payload.items()}

    def lighting_payload(self) -> dict:
        """完整光照定义 + 当前激活档 → 面板视图 lighting 字段载荷（前端下拉选项
        与 applyLighting 消费；结构与出图载荷 RenderSnapshot.lighting_payload
        同构——均带 preset（active 预设展开定义），JS 侧同一消费路径）。"""
        payload = self._definition.payload()
        payload["active"] = self._lighting
        payload["preset"] = payload["presets"][self._lighting]
        return payload


class RenderState:
    """环境光档 / 材质档 / 镜头畸变 / 相机视场角 / 托盘框线线宽的唯一运行态
    （deep module，#923）。

    构造注入完整光照定义（yaml 真相源加载结果）与材质档案目录；激活档 id / 激活
    档案名 / 畸变系数 / 视场角 / 线宽为运行态（启动初值由构造参数给出，面板 API
    经 set_* 原子切换）。切换只影响下一帧（下一次 snapshot），在途快照不受影响。
    相机视场角（#1413）经 `camera.frame_from_world_snapshot(fov_deg=...)` 帧级
    覆盖进入快照 CameraFrame（fx/fy 随 FOV 重算，WebGL 与 OptiX 双端零改动消费）。
    """

    def __init__(
        self,
        lighting: LightingDefinition,
        materials: MaterialCatalog,
        active_lighting: str,
        active_materials: dict[str, str],
        distortion: tuple[float, float, float, float, float],
        tray_line_width: float,
        camera_fov_deg: float = DEFAULT_CAMERA_FOV_DEG,
        exposure: float = DEFAULT_EXPOSURE,
        grain: float = DEFAULT_GRAIN,
        card_textures: CardTextureService | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._lighting_def = lighting
        self._catalog = materials
        # 任务卡像素契约服务（#960）：缺省自建；组合根（runner/create_panel_app）
        # 显式构造一个实例注入，保证上传校验与渲染解码共享同一缓存
        self._card_textures = card_textures if card_textures is not None else CardTextureService()
        if active_lighting not in lighting.presets:
            raise SimulatorError(f"环境光档预设不存在: {active_lighting!r}（可选：{sorted(lighting.presets)}）")
        self._active_lighting = active_lighting
        # 激活档案名构造即校验（catalog 内已校验档案，这里再把关归属）
        frozen: dict[str, str] = {}
        for surface, name in active_materials.items():
            frozen[surface] = self._catalog.profile(surface, name).name
        self._active_materials: dict[str, str] = frozen
        self._distortion = validate_distortion(distortion)
        self._tray_line_width = validate_tray_line_width(tray_line_width)
        self._camera_fov_deg = validate_camera_fov(camera_fov_deg)
        self._exposure = validate_exposure(exposure)
        self._grain = validate_grain(grain)

    @property
    def card_textures(self) -> CardTextureService:
        """注入的任务卡像素契约服务（只读；#960）。

        供组合根装配接线核对「RenderState 与 panel app 持同一实例」（上传校验与
        渲染解码共享缓存），测试据此锁装配不回归（MotionExecutor.busy 同款只读
        属性先例）。
        """
        return self._card_textures

    def view(self) -> RenderStateView:
        """当前运行态冻结只读视图（面板 GET/回显的唯一读点）。"""
        with self._lock:
            materials = MappingProxyType(dict(self._active_materials))
            materials_payload = MappingProxyType(
                {
                    surface: self._catalog.profile(surface, name).payload()
                    for surface, name in self._active_materials.items()
                }
            )
            return RenderStateView(
                lighting=self._active_lighting,
                definition=self._lighting_def,
                materials=materials,
                materials_payload=materials_payload,
                distortion=self._distortion,
                tray_line_width=self._tray_line_width,
                camera_fov_deg=self._camera_fov_deg,
                exposure=self._exposure,
                grain=self._grain,
            )

    def set_lighting(self, preset_id: str) -> None:
        """切换环境光档（Python 预设表校验后原子替换；只影响下一帧）。

        未知预设 id 当场抛 SimulatorError（#923：预设表唯一真相源在 Python，
        不再「放行等 JS 出图报错」）。只动环境光层——腕部光开关归 DO_00 协议链，
        本状态不持有开关。
        """
        with self._lock:
            if preset_id not in self._lighting_def.presets:
                raise SimulatorError(f"环境光档预设不存在: {preset_id!r}（可选：{sorted(self._lighting_def.presets)}）")
            self._active_lighting = preset_id

    def set_material(self, surface: str, profile_name: str) -> None:
        """切换某表面的材质档案（经 MaterialCatalog 校验后原子替换）。

        档案不存在 / 不属于该 surface（含跨组）当场抛 SimulatorError。
        """
        with self._lock:
            profile = self._catalog.profile(surface, profile_name)
            self._active_materials[surface] = profile.name

    def set_distortion(self, coeffs: tuple[float, ...] | list[float]) -> None:
        """切换镜头畸变五系数（validate_distortion 校验后原子替换）。"""
        with self._lock:
            self._distortion = validate_distortion(coeffs)

    def set_tray_line_width(self, width_m: float) -> None:
        """切换托盘框线打印纹线宽（#1350；validate_tray_line_width 校验后原子
        替换，0.1~0.6mm 范围外抛 SimulatorError）。"""
        with self._lock:
            self._tray_line_width = validate_tray_line_width(width_m)

    def set_camera_fov(self, fov_deg: float) -> None:
        """切换相机水平视场角（#1413；validate_camera_fov 校验后原子替换，
        40~80° 范围外抛 SimulatorError）。只影响下一帧——下一帧快照的
        CameraFrame.fx/fy 按新 FOV 重算，WebGL/OptiX 双端随快照生效。"""
        with self._lock:
            self._camera_fov_deg = validate_camera_fov(fov_deg)

    def set_exposure(self, exposure: float) -> None:
        """切换通光量（#1414；validate_exposure 校验后原子替换，0.25~4.0 范围
        外抛 SimulatorError）。只影响下一帧——下一帧快照的 exposure 字段直传
        WebGL tone map uniform 与 OptiX 后处理内核（Neutral 曲线前乘曝光）。"""
        with self._lock:
            self._exposure = validate_exposure(exposure)

    def set_grain(self, grain: float) -> None:
        """切换出图颗粒幅度（#1419；validate_grain 校验后原子替换，0.0~0.05
        范围外抛 SimulatorError，0 = 关闭颗粒）。只影响下一帧——下一帧快照的
        grain 字段直传 WebGL finish pass uniform 与 OptiX 后处理内核
        （tone map 后线性域加性亮度噪声，两链同一语义）。"""
        with self._lock:
            self._grain = validate_grain(grain)

    def available_materials(self) -> dict[str, list[str]]:
        """可用材质清单（{surface: [档案名]}，委托 MaterialCatalog 唯一扫描）。"""
        return self._catalog.available()

    def catalog_payloads(self) -> dict[str, dict[str, dict]]:
        """全目录档案 → {surface: {档案名: 完整档案}}（GET /api/materials 的
        profiles 字段——前端下拉 label 与 applyMaterials 消费同一份数据，#923）。"""
        grouped = self._catalog.available()
        return {
            surface: {name: self._catalog.profile(surface, name).payload() for name in names}
            for surface, names in grouped.items()
        }

    def snapshot(self, world: SimWorld, camera: VirtualCamera) -> RenderSnapshot:
        """原子生成不可变渲染快照（一帧 CAPTURE 的起点，ADR 0025 决策 4；#960 两阶段）。

        第一阶段（持有 state 锁）：调用 `world.render_snapshot()`（世界级锁，锁序
        state → world）与 `camera.frame_from_world_snapshot()`（纯数学），冻结
        世界读数（含任务卡原始字节 image_bytes）、active 光照完整定义、active
        材质完整档案、畸变与腕部光开关——**随后释放全部锁**。

        第二阶段（锁外）：对冻结的 `CardSnapshot.image_bytes` 调
        `CardTextureService.resolve()` 解码为规范化 `card_textures`（无图 → 确定性
        占位卡），并用 `dataclasses.replace` 把各 `image_bytes` 清为 None 构造
        最终 world snapshot——慢速渲染只消费快照，世界与渲染状态立即恢复可写，
        解码/哈希不占用任何锁（#960 锁纪律）。
        """
        # ---------- 第一阶段：锁内冻结（state → world，锁序不变） ----------
        with self._lock:
            world_snapshot = world.render_snapshot()
            frame = camera.frame_from_world_snapshot(world_snapshot, fov_deg=self._camera_fov_deg)
            materials = MappingProxyType(
                {surface: self._catalog.profile(surface, name) for surface, name in self._active_materials.items()}
            )
            lighting = self._lighting_def
            active_lighting = self._active_lighting
            distortion = self._distortion
            tray_line_width = self._tray_line_width
            exposure = self._exposure
            grain = self._grain
        # ---------- 第二阶段：锁外解码任务卡像素（#960） ----------
        card_textures = tuple(
            self._card_textures.resolve(card.slot_index, card.image_bytes) for card in world_snapshot.task_cards
        )
        # 表面程序纹理在锁外生成/取缓存，避免百万像素计算占用 state/world 锁。
        surface_textures_by_id: dict[str, TextureMap] = {}
        surface_bindings: dict[str, SurfaceTextureBinding] = {}
        geometry = world_snapshot.geometry
        for surface, profile in materials.items():
            if profile.texture is None:
                continue
            if profile.texture_spec_version is None:
                raise SimulatorError(f"材质档案 {profile.name!r} 声明纹理但缺少 texture_spec_version")
            generated = generate_surface_texture(profile.texture, profile.texture_spec_version)
            for resource in generated:
                surface_textures_by_id[resource.id] = resource
            half_u, half_v = (
                (geometry.table_half_extent, geometry.table_half_extent)
                if surface == "table"
                else (geometry.plate_half_x, geometry.plate_half_y)
            )
            tile_size = generated[0].tile_size_m
            surface_bindings[surface] = SurfaceTextureBinding(
                surface=surface,
                map_ids=tuple(resource.id for resource in generated),
                repeat_u=(2.0 * half_u) / tile_size,
                repeat_v=(2.0 * half_v) / tile_size,
            )
        # 方块贴纸/槽色块打印斑驳（issue #1417）：固定场景资源（无材质档案版本
        # 声明——版本冻结点在 textures.BLOCK_PRINT_MOTTLE），无条件注入并随既有
        # surface_textures 通道下发——WebGL 与 OptiX 消费同一份字节（ADR 0027）。
        # 2026-09 渲染对齐真机起贴纸用 v2 三件套（albedo+roughness+normal 半光膜），
        # 槽色块保持 v1 albedo（哑光打印件，v2 斑驳幅度对槽色块过强）——两版并存注入
        for resource in generate_surface_texture(*BLOCK_PRINT_MOTTLE):
            surface_textures_by_id[resource.id] = resource
        for resource in generate_surface_texture(*SLOT_PRINT_MOTTLE):
            surface_textures_by_id[resource.id] = resource
        cleared_world = replace(
            world_snapshot,
            task_cards=tuple(replace(card, image_bytes=None) for card in world_snapshot.task_cards),
        )
        return RenderSnapshot(
            world=cleared_world,
            camera=frame,
            lighting=lighting,
            active_lighting=active_lighting,
            wrist_light=world_snapshot.toolhead.light_on,
            materials=materials,
            distortion=distortion,
            tray_line_width=tray_line_width,
            exposure=exposure,
            grain=grain,
            card_textures=tuple(sorted(card_textures, key=lambda texture: texture.slot_index)),
            surface_textures=tuple(surface_textures_by_id.values()),
            surface_texture_bindings=MappingProxyType(surface_bindings),
        )
