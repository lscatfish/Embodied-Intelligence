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


def test_paper_v2_contract_and_determinism() -> None:
    """#1416 paper v2：v1 基底 + 细划痕/脏污点/roughness 低频不均（golden 指纹锚
    + 确定性缓存；幅度上限以六色检出契约为闸——近白保持 + 幅值有界断言）。"""
    v1_albedo, _ = generate_surface_texture("paper", "v1")
    resources = generate_surface_texture("paper", "v2")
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
    assert generate_surface_texture("paper", "v2") is resources
    assert albedo.fingerprint == "d1a81466dfaa71910b140430c187926d37b3582257d374cee9dc6b88b06a65ad"
    assert roughness.fingerprint == "2c24fbb1578218bec1d929169e8e6f445502fc63e4c80abaddd75bfb740b9ce9"
    # 语义：v2 在 v1 基底上加瑕疵层（字节不同）+ 幅度有界（脏污最暗 8% → 全域
    # 白度下限 234，仍处灰白区不近色域；roughness 低频 ±0.08 扩出 v1 的
    # 150~207 量程到 138~218，均值基本不动 = 低频零均值叠加）
    assert albedo.bytes != v1_albedo.bytes
    albedo_min = np.frombuffer(albedo.bytes, dtype=np.uint8).reshape(albedo.height, albedo.width, 3)[:, :, 0].min()
    v1_min = np.frombuffer(v1_albedo.bytes, dtype=np.uint8).reshape(v1_albedo.height, v1_albedo.width, 3)[:, :, 0].min()
    roughness_pixels = np.frombuffer(roughness.bytes, dtype=np.uint8).reshape(roughness.height, roughness.width)
    assert v1_min == 246  # #1416 基底锚：v1 全域白度下限（246）不被 v2 破坏
    assert 230 <= albedo_min < v1_min  # 瑕疵层确实生效（最低点由划痕/脏污拉低），且不越 8% 下限
    assert roughness_pixels.min() < 145 and roughness_pixels.max() > 212  # 低频不均扩出 v1 量程
    assert 170 < roughness_pixels.mean() < 190  # 均值档不变（零均值低频叠加）


def test_unknown_version_is_explicit_error() -> None:
    # #1416：paper 注册 v2 后反例换 v3（原 ("paper","v2") 已是合法版本）
    with pytest.raises(SimulatorError, match="未知程序纹理规范"):
        DEFAULT_TEXTURE_REGISTRY.generate("paper", "v3")


def test_registry_is_pluggable() -> None:
    registry = type(DEFAULT_TEXTURE_REGISTRY)()
    spec = TextureFamilySpec("test", "v1", 0.9, (("albedo", 1, 1, "RGB8", "srgb", 3),))
    registry.register(spec, lambda _: ())
    with pytest.raises(SimulatorError, match="纹理生成器输出 map"):
        registry.generate("test", "v1")
