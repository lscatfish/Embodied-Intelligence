# SPDX-License-Identifier: Apache-2.0
"""#956 Python 程序纹理规范资源测试。"""

import numpy as np
import pytest

from simulator.render.textures import (
    DEFAULT_TEXTURE_REGISTRY,
    TEXTURE_TILE_SIZE_M,
    TextureFamilySpec,
    generate_surface_texture,
)
from simulator.world.errors import SimulatorError


def test_paper_v1_contract_and_cache() -> None:
    resources = generate_surface_texture("paper", "v1")
    assert [resource.map_type for resource in resources] == ["albedo", "roughness"]
    albedo, roughness = resources
    assert (albedo.width, albedo.height, albedo.encoding, albedo.color_space, albedo.channels) == (
        2048,
        2048,
        "RGB8",
        "srgb",
        3,
    )
    assert (roughness.width, roughness.height, roughness.encoding, roughness.color_space, roughness.channels) == (
        1024,
        1024,
        "R8",
        "linear",
        1,
    )
    assert albedo.tile_size_m == roughness.tile_size_m == TEXTURE_TILE_SIZE_M
    assert generate_surface_texture("paper", "v1") is resources
    assert albedo.fingerprint == "9ed97cf738dc4afa979c38c68d0dad3a760a29595f115d7605f403e023a4cdb8"
    assert roughness.fingerprint == "3d103ac9644fa517ef2e98546a351aa83361fa3be5b80f2037de9de3947f346a"
    assert list(roughness.bytes[:1]) == [152]
    center = roughness.height // 2 * roughness.width + roughness.width // 2
    assert list(roughness.bytes[center : center + 1]) == [154]


def test_steel_v1_contract() -> None:
    resources = generate_surface_texture("steel", "v1")
    assert [resource.map_type for resource in resources] == ["albedo", "normal"]
    assert all(resource.width == resource.height == 1024 for resource in resources)
    assert resources[0].encoding == "RGB8" and resources[0].color_space == "srgb"
    assert resources[1].encoding == "RGB8" and resources[1].color_space == "linear"
    assert resources[0].fingerprint == "2420a9915bfdd5fa545695aff9381136ee529a69dbab02e00b1f026c36dabf9d"
    assert resources[1].fingerprint == "3212983ea184248c28d15dfad9750acb8484c46cc855cbf61f1a1d4e9aeded34"
    assert list(resources[1].bytes[:3]) == [131, 121, 255]


def test_foam_v1_contract_and_determinism() -> None:
    """#1415 泡沫板纹理族：albedo 细颗粒 + roughness 低频光泽斑（golden 指纹锚 +
    确定性缓存；近白小幅值，参数取值经同机位对比图迭代定稿）。"""
    resources = generate_surface_texture("foam", "v1")
    assert [resource.map_type for resource in resources] == ["albedo", "roughness"]
    albedo, roughness = resources
    assert (albedo.width, albedo.height, albedo.encoding, albedo.color_space, albedo.channels) == (
        2048,
        2048,
        "RGB8",
        "srgb",
        3,
    )
    assert (roughness.width, roughness.height, roughness.encoding, roughness.color_space, roughness.channels) == (
        1024,
        1024,
        "R8",
        "linear",
        1,
    )
    assert albedo.tile_size_m == roughness.tile_size_m == TEXTURE_TILE_SIZE_M
    # 确定性：同参数重复生成同字节（进程级缓存命中同一资源对象）
    assert generate_surface_texture("foam", "v1") is resources
    assert albedo.fingerprint == "b275421e5c6cec4114df68276fb15770aea436db6971278ac2cd6a90720ec7a0"
    assert roughness.fingerprint == "570e5a2f45b1476031fdbac6a9302c26b32d22ee8550411bcaa0b362b7f1f882"
    # 近白小幅值语义：albedo 全域 247~255（细颗粒/斑驳不改变基色白度），
    # roughness 全域 189~255（低频光泽斑：有效 ≈0.55×(0.74~1.0)，无死区）
    albedo_pixels = np.frombuffer(albedo.bytes, dtype=np.uint8).reshape(albedo.height, albedo.width, 3)
    roughness_pixels = np.frombuffer(roughness.bytes, dtype=np.uint8).reshape(roughness.height, roughness.width)
    assert albedo_pixels.min() >= 247 and albedo_pixels.max() == 255
    assert roughness_pixels.min() == 189 and roughness_pixels.max() == 255
    assert roughness_pixels.mean() < 254.0  # 全图非饱和（非单一 255 平板）


def test_unknown_version_is_explicit_error() -> None:
    with pytest.raises(SimulatorError, match="未知程序纹理规范"):
        DEFAULT_TEXTURE_REGISTRY.generate("paper", "v2")


def test_registry_is_pluggable() -> None:
    registry = type(DEFAULT_TEXTURE_REGISTRY)()
    spec = TextureFamilySpec("test", "v1", 0.9, (("albedo", 1, 1, "RGB8", "srgb", 3),))
    registry.register(spec, lambda _: ())
    with pytest.raises(SimulatorError, match="纹理生成器输出 map"):
        registry.generate("test", "v1")
