# SPDX-License-Identifier: Apache-2.0
"""#956 Python 程序纹理规范资源测试。"""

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


def test_unknown_version_is_explicit_error() -> None:
    with pytest.raises(SimulatorError, match="未知程序纹理规范"):
        DEFAULT_TEXTURE_REGISTRY.generate("paper", "v2")


def test_registry_is_pluggable() -> None:
    registry = type(DEFAULT_TEXTURE_REGISTRY)()
    spec = TextureFamilySpec("test", "v1", 0.9, (("albedo", 1, 1, "RGB8", "srgb", 3),))
    registry.register(spec, lambda _: ())
    with pytest.raises(SimulatorError, match="纹理生成器输出 map"):
        registry.generate("test", "v1")
