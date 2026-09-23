# SPDX-License-Identifier: Apache-2.0
"""#956 Python 程序纹理规范资源测试。"""

import numpy as np
import pytest

from simulator.render.textures import (
    BLOCK_PRINT_MOTTLE,
    DEFAULT_TEXTURE_REGISTRY,
    TEXTURE_TILE_SIZE_M,
    TextureFamilySpec,
    generate_surface_texture,
)
from simulator.world.errors import SimulatorError

# paper v1 golden 锚（test_paper_v1_contract_and_cache 锁定值与本文档常量单一来源）：
# v2 用例的语义断言（v2 ≠ v1、白度下限）直接引用这些常量，不再重复生成 v1——
# v1 全尺寸生成约 2.4s，压 v2 用例单测时长回退 <5s（评审 P2-3：实测 6.03s）
_PAPER_V1_ALBEDO_FINGERPRINT = "9ed97cf738dc4afa979c38c68d0dad3a760a29595f115d7605f403e023a4cdb8"
_PAPER_V1_ROUGHNESS_FINGERPRINT = "3d103ac9644fa517ef2e98546a351aa83361fa3be5b80f2037de9de3947f346a"
_PAPER_V1_ALBEDO_MIN = 246


@pytest.mark.xdist_group("texture_generation")  # 生成类测试串行：#926 render_gpu 同模式，防并发内存带宽争抢拖慢单测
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
    assert albedo.fingerprint == _PAPER_V1_ALBEDO_FINGERPRINT
    assert roughness.fingerprint == _PAPER_V1_ROUGHNESS_FINGERPRINT
    assert list(roughness.bytes[:1]) == [152]
    center = roughness.height // 2 * roughness.width + roughness.width // 2
    assert list(roughness.bytes[center : center + 1]) == [154]


@pytest.mark.xdist_group("texture_generation")  # 生成类测试串行：#926 render_gpu 同模式，防并发内存带宽争抢拖慢单测
def test_steel_v1_contract() -> None:
    resources = generate_surface_texture("steel", "v1")
    assert [resource.map_type for resource in resources] == ["albedo", "normal"]
    assert all(resource.width == resource.height == 1024 for resource in resources)
    assert resources[0].encoding == "RGB8" and resources[0].color_space == "srgb"
    assert resources[1].encoding == "RGB8" and resources[1].color_space == "linear"
    assert resources[0].fingerprint == "2420a9915bfdd5fa545695aff9381136ee529a69dbab02e00b1f026c36dabf9d"
    assert resources[1].fingerprint == "3212983ea184248c28d15dfad9750acb8484c46cc855cbf61f1a1d4e9aeded34"
    assert list(resources[1].bytes[:3]) == [131, 121, 255]


@pytest.mark.xdist_group("texture_generation")  # 生成类测试串行：#926 render_gpu 同模式，防并发内存带宽争抢拖慢单测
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


@pytest.mark.xdist_group("texture_generation")  # 生成类测试串行：#926 render_gpu 同模式，防并发内存带宽争抢拖慢单测
def test_paper_v2_contract_and_determinism() -> None:
    """#1416 paper v2：v1 基底 + 细划痕/脏污点/roughness 低频不均（golden 指纹锚
    + 确定性缓存；幅度上限以六色检出契约为闸——近白保持 + 幅值有界断言）。

    只生成 v2 一份（v1 基线经模块级 golden 常量比对，不重复生成——评审 P2-3
    实测 6.03s 的根因是 v1+v2 两次全尺寸生成，压回 <5s 目标）。
    """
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
    # 语义：v2 与 v1 基底不同（两种地图指纹均变 = 瑕疵层确实生效）+ 幅度有界
    # （脏污最暗 8% → 全域白度下限 234 仍处灰白区不近色域；roughness 低频 ±0.08
    # 扩出 v1 的 150~207 量程到 138~218，均值基本不动 = 低频零均值叠加）
    assert albedo.fingerprint != _PAPER_V1_ALBEDO_FINGERPRINT
    assert roughness.fingerprint != _PAPER_V1_ROUGHNESS_FINGERPRINT
    albedo_min = np.frombuffer(albedo.bytes, dtype=np.uint8).reshape(albedo.height, albedo.width, 3)[:, :, 0].min()
    # 下限 230 = 脏污 8% 暗度单层落白底（≈235）− 余量；划痕×脏污同点叠加最深理论
    # ~227 本种子未出现（golden 锁死该组合，调种子/参数需同步此口径）
    assert 230 <= albedo_min < _PAPER_V1_ALBEDO_MIN  # 瑕疵层确实生效（最低点被拉深），且不越 8% 余量
    roughness_pixels = np.frombuffer(roughness.bytes, dtype=np.uint8).reshape(roughness.height, roughness.width)
    assert roughness_pixels.min() < 145 and roughness_pixels.max() > 212  # 低频不均扩出 v1 量程
    assert 170 < roughness_pixels.mean() < 190  # 均值档不变（零均值低频叠加）


@pytest.mark.xdist_group("texture_generation")  # 生成类测试串行：#926 render_gpu 同模式，防并发内存带宽争抢拖慢单测
def test_print_mottle_v1_contract_and_determinism() -> None:
    """#1417 打印斑驳纹理族 v1（ADR 0027 旧版本保留）：低幅乘性 albedo 调制图。

    灰度中值 1.0 附近（值域 [249, 255] = 255×(1±3%) 内——红线 ≤±3% 不破；
    正端截断于 255 → 分布呈暗尾偏斜 = 底色保持 + 斑驳暗斑的期望形态；乘性等比
    缩放是色域不变式——HSV 色相/饱和度在等比缩放下数学不变，六色检出契约兜底）。
    golden 指纹锚 + 确定性缓存（同参数重复生成同字节）。显式取 v1——
    BLOCK_PRINT_MOTTLE 冻结点已切 v2（2026-09 渲染对齐真机），v1 字节不动。
    """
    resources = generate_surface_texture("print_mottle", "v1")
    assert [resource.map_type for resource in resources] == ["albedo"]
    (albedo,) = resources
    assert (albedo.width, albedo.height, albedo.encoding, albedo.color_space, albedo.channels) == (
        512,
        512,
        "RGB8",
        "srgb",
        3,
    )
    assert albedo.tile_size_m == TEXTURE_TILE_SIZE_M
    assert albedo.fingerprint == "b11ea7afe2c6b80e595ae1568a378b2af1e124e75edae8ec3373bf59dd7c46bf"
    # 确定性：同参数重复生成同字节（进程级缓存命中同一资源对象）
    assert generate_surface_texture("print_mottle", "v1") is resources
    albedo_pixels = np.frombuffer(albedo.bytes, dtype=np.uint8).reshape(albedo.height, albedo.width, 3)[:, :, 0]
    # 幅度红线（≤±3% 乘性）：255×(1−0.03)=247.35 取整后 247 为理论下限，本种子实测 249
    assert albedo_pixels.min() >= 247
    assert albedo_pixels.max() == 255
    assert albedo_pixels.min() < 252  # 确有斑驳暗斑（非平整平板）
    assert albedo_pixels.mean() < 254.5  # 全域存在调制（非全 255 饱和）


@pytest.mark.xdist_group("texture_generation")
def test_print_mottle_v2_contract_and_determinism() -> None:
    """print_mottle v2（2026-09 渲染对齐真机）：albedo 细斑驳 + 半光膜微表面三件套。

    真机锚（data/real 00_20260921223008020074.jpeg 等）：块顶贴纸 rel_std≈19% 含
    受光梯度、纯纹理口径 ≈10~15%、最暗斑 ≈0.7×均值；覆膜半光 → roughness 均值
    0.75（×贴纸标量 0.55 → 有效 ≈0.41 缎面）+ 微起伏细闪。albedo 仍是乘性等比
    调制（HSV 色相/饱和度不变式，六色检出契约兜底）。golden 指纹锚 + 确定性缓存；
    BLOCK_PRINT_MOTTLE 冻结点 = v2。
    """
    assert BLOCK_PRINT_MOTTLE == ("print_mottle", "v2")
    resources = generate_surface_texture(*BLOCK_PRINT_MOTTLE)
    assert [resource.map_type for resource in resources] == ["albedo", "roughness", "normal"]
    albedo, roughness, normal = resources
    assert (albedo.encoding, albedo.color_space, albedo.channels) == ("RGB8", "srgb", 3)
    assert (roughness.encoding, roughness.color_space, roughness.channels) == ("R8", "linear", 1)
    assert (normal.encoding, normal.color_space, normal.channels) == ("RGB8", "linear", 3)
    assert albedo.fingerprint == "3576d92d2fb611dd45c29dff79f03e02fdb163b5d6b29fb551c158493d30e31e"
    assert roughness.fingerprint == "54342690b91d572c55111d1ab592959e789595bfc104003e619dcb222b493764"
    assert normal.fingerprint == "4d5b9d1c70a9dceb4bb8ac247876b382f0efbc80c795f2ef20b9c93ac413a55f"
    # 确定性：同参数重复生成同字节（进程级缓存命中同一资源对象）
    assert generate_surface_texture(*BLOCK_PRINT_MOTTLE) is resources
    albedo_pixels = np.frombuffer(albedo.bytes, dtype=np.uint8).reshape(albedo.height, albedo.width, 3)[:, :, 0]
    # 斑驳幅度：rel_std ≈7%（纹理口径；渲染成图块顶目标 10~15% 含镜面细闪与受光
    # 梯度）+ 暗尾 ≈0.66×均值（真机 0.7 口径，余量锁偏差不锁死值）
    rel_std = albedo_pixels.std() / albedo_pixels.mean()
    assert 0.05 < rel_std < 0.10
    assert 0.55 < albedo_pixels.min() / albedo_pixels.mean() < 0.75
    roughness_pixels = np.frombuffer(roughness.bytes, dtype=np.uint8).reshape(roughness.height, roughness.width)
    # 半光膜均值档 0.80（亮尾截断于 1.0 → 实测略低）+ 微起伏量程下限 0.3
    # （rint 银行家舍入：0.3×255=76.5 → 76）
    assert 0.75 < roughness_pixels.mean() / 255.0 < 0.83
    assert roughness_pixels.min() >= 75
    # normal：z 占优微起伏（x/y 通道中值 0.5 附近、z 通道接近 1.0）
    normal_pixels = np.frombuffer(normal.bytes, dtype=np.uint8).reshape(normal.height, normal.width, 3)
    assert 0.45 < normal_pixels[:, :, 0].mean() / 255.0 < 0.55
    assert normal_pixels[:, :, 2].mean() / 255.0 > 0.9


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
