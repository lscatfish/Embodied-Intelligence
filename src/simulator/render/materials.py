# SPDX-License-Identifier: Apache-2.0
"""材质档案目录（#923 / ADR 0025：档案参数唯一数据源 + 唯一完整校验点）。

材质参数模型 = glTF metallic-roughness（baseColor + metalness + roughness，涂漆
面加 clearcoat，可选程序纹理族）。档案目录 `simulator_materials/*.json`（入库，与
simulator.yaml 同级）是参数唯一数据源；本模块扫描并**完整校验**档案（原 JS 侧
scene/materials.js parseProfile 的校验职责迁入 Python——Python 推入完整档案后
JS 只做参数映射与应用，不再运行时 fetch/校验）。web 路由的可用清单
（`MaterialCatalog.available()`）与激活校验（`MaterialCatalog.profile()`）都消费
同一目录扫描，全仓库无第二处档案解析。

值对象职责纪律：MaterialProfile 只描述档案内容（结构），不做 I/O；目录扫描/
JSON 读取住 `load_material_catalog`（唯一文件协议实现，mount.py 只读激活档案名、
不碰文件目录协议）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from simulator.config.mount import MATERIAL_SURFACES
from simulator.world.errors import SimulatorError

# 材质档案目录（入库，与 simulator.yaml 同级）：锚定方式同 mount.MOUNT_CONFIG_PATH
# （本文件位于 <root>/src/simulator/render/materials.py）；挂为面板静态路由
# /materials/ 供归档查阅，运行时渲染不再 fetch（Python 推入完整档案）
MATERIALS_DIR = Path(__file__).resolve().parents[3] / "simulator_materials"

# baseColor 档案格式："0xRRGGBB" 字符串（glTF 档案人类可读写法）
_BASE_COLOR_RE = re.compile(r"^0x[0-9a-fA-F]{6}$")
# [0,1] 有界参数键（越界抛错）
_BOUNDED_KEYS = ("metalness", "roughness", "clearcoat", "clearcoatRoughness")
# 档案必需键全集（缺键抛错，不静默补默认）。surface = 档案归属表面（白名单值）
_PROFILE_KEYS = ("name", "label", "surface", "baseColor", "metalness", "roughness", "clearcoat", "clearcoatRoughness")


@dataclass(frozen=True)
class MaterialProfile:
    """一档已校验的材质档案（glTF metallic-roughness 值对象）。

    base_color 已从 "0xRRGGBB" 字符串解析为 int（THREE.Color 构造口径）；texture
    为可选程序纹理族名（族合法性由 scene/textures/ 注册表在应用时校验，与
    lighting「未知 id 出图时抛错」同分工）。payload() 产出 JS materialFromProfile
    直接消费的结构（键名保持档案原生 camelCase）。
    """

    name: str
    label: str
    surface: str
    base_color: int
    metalness: float
    roughness: float
    clearcoat: float
    clearcoat_roughness: float
    texture: str | None
    texture_spec_version: str | None

    def payload(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "surface": self.surface,
            "baseColor": self.base_color,
            "metalness": self.metalness,
            "roughness": self.roughness,
            "clearcoat": self.clearcoat,
            "clearcoatRoughness": self.clearcoat_roughness,
            "texture": self.texture,
            "texture_spec_version": self.texture_spec_version,
        }


def _parse_profile(path: Path) -> MaterialProfile:
    """单个档案 JSON → 已校验 MaterialProfile（坏档案抛 SimulatorError 带路径）。

    校验规则（原 JS parseProfile 迁移，唯一校验源）：缺键 / name/label 非空串 /
    surface 不在白名单 / baseColor 非 "0xRRGGBB" / 有界参数非数值或越界 [0,1] /
    texture 非空字符串 → 抛错（档案是唯一数据源，坏档案必须暴露，不静默回落）。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SimulatorError(f"材质档案读取失败: {path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise SimulatorError(f"材质档案 {path} 必须是 JSON 对象")
    missing = [k for k in _PROFILE_KEYS if k not in raw]
    if missing:
        raise SimulatorError(f"材质档案 {path} 缺少必需键: {missing}（合法键：{list(_PROFILE_KEYS)}）")
    for key in ("name", "label"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise SimulatorError(f"材质档案 {path} 的 `{key}` 必须是非空字符串，得到 {raw[key]!r}")
    if raw["surface"] not in MATERIAL_SURFACES:
        raise SimulatorError(
            f"材质档案 {path} 的 `surface` 必须是表面白名单值（{list(MATERIAL_SURFACES)}），得到 {raw['surface']!r}"
        )
    if not isinstance(raw["baseColor"], str) or not _BASE_COLOR_RE.match(raw["baseColor"]):
        raise SimulatorError(f'材质档案 {path} 的 `baseColor` 必须是 "0xRRGGBB" 字符串，得到 {raw["baseColor"]!r}')
    for key in _BOUNDED_KEYS:
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= float(value) <= 1.0:
            raise SimulatorError(f"材质档案 {path} 的 `{key}` 必须是 [0,1] 内数值，得到 {value!r}")
    texture = raw.get("texture")
    if texture is not None and (not isinstance(texture, str) or not texture.strip()):
        raise SimulatorError(f"材质档案 {path} 的 `texture` 必须是非空字符串（纹理族名），得到 {texture!r}")
    texture_spec_version = raw.get("texture_spec_version")
    if texture is not None and (not isinstance(texture_spec_version, str) or not texture_spec_version.strip()):
        raise SimulatorError(f"材质档案 {path} 使用纹理时必须提供非空 `texture_spec_version`")
    if texture is None and texture_spec_version is not None:
        raise SimulatorError(f"材质档案 {path} 未声明 texture，不得提供 texture_spec_version")
    return MaterialProfile(
        name=raw["name"],
        label=raw["label"],
        surface=raw["surface"],
        base_color=int(raw["baseColor"], 16),
        metalness=float(raw["metalness"]),
        roughness=float(raw["roughness"]),
        clearcoat=float(raw["clearcoat"]),
        clearcoat_roughness=float(raw["clearcoatRoughness"]),
        texture=texture,
        texture_spec_version=texture_spec_version,
    )


class MaterialCatalog:
    """已校验材质档案目录（surface 归组 + 激活校验的唯一实现）。

    构造后只读（profiles 冻结）；目录扫描与档案校验在 load_material_catalog
    一次完成——catalog 内的档案保证已校验，profile()/available() 不再触碰文件。
    """

    def __init__(self, profiles: Mapping[str, MaterialProfile]) -> None:
        self._profiles = MappingProxyType(dict(profiles))

    def profile(self, surface: str, name: str) -> MaterialProfile:
        """取 surface 归组的已校验档案；档案不存在或归属错配抛 SimulatorError。

        激活/切换的唯一校验入口（面板 POST /api/materials/activate 与
        RenderState.set_material 同源走这里，跨组档案不混入）。
        """
        found = self._profiles.get(name)
        if found is None:
            raise SimulatorError(
                f"材质档案不存在: {name}（可扫描 simulator_materials/ 目录，可用：{sorted(self._profiles)}）"
            )
        if found.surface != surface:
            raise SimulatorError(f"材质档案 {name} 不属于表面 {surface}（档案归属：{found.surface}）")
        return found

    def available(self) -> dict[str, list[str]]:
        """按 surface 归组的可用档案名（{surface: [档案名]}，排序稳定）。"""
        grouped: dict[str, list[str]] = {surface: [] for surface in MATERIAL_SURFACES}
        for name in sorted(self._profiles):
            grouped[self._profiles[name].surface].append(name)
        return grouped


def load_material_catalog(root: Path = MATERIALS_DIR) -> MaterialCatalog:
    """扫描材质档案目录并完整校验 → MaterialCatalog（唯一文件目录协议实现）。

    目录缺失 = 仓库损坏 → SimulatorError，不兜底（与 create_panel_app 静态路由
    挂载同口径）。每个 *.json 档案逐个完整校验，坏档案立即抛错（带路径）。
    """
    if not root.is_dir():
        raise SimulatorError(f"材质档案目录缺失（仓库损坏）: {root}")
    profiles = {path.stem: _parse_profile(path) for path in sorted(root.glob("*.json"))}
    return MaterialCatalog(profiles)
