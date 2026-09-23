# SPDX-License-Identifier: Apache-2.0
"""表面程序纹理规范资源与可插拔生成器（issue #956）。

生成器只负责把 ``family + spec_version`` 转换为不可变 map 资源；渲染器、材质
档案和 native adapter 不在本模块生成纹理。第一版数学与现有 WebGL 纹理族保持
一致，资源以物理米尺度描述 UV，供两个后端共享同一份字节。
"""

from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np

from simulator.world.errors import SimulatorError

# 默认生成版本 = 当前最新（issue #1416 后 paper v2）；材质档案必须显式声明版本
# （ADR 0027：版本冻结到档案），本常量只服务无版本参数的便捷调用与测试预热。
TEXTURE_SPEC_VERSION = "v2"
TEXTURE_TILE_SIZE_M = 0.9
# 纸纹浅渍/脏污微点的截断半径（归一化距离 d）：d 超过该值时 stain·0.53 < 2⁻⁵⁴，
# 对 float64 乘法恒等（1.0 - s 舍入为 1.0）——窗口化更新的位级安全边界
_STAIN_CUTOFF_D = 4.5


@dataclass(frozen=True, slots=True)
class TextureMap:
    """不可变规范纹理 map（字节按行紧密排列）。"""

    id: str
    family: str
    spec_version: str
    map_type: str
    width: int
    height: int
    encoding: str
    color_space: str
    channels: int
    bytes: bytes
    fingerprint: str
    tile_size_m: float = TEXTURE_TILE_SIZE_M

    def __post_init__(self) -> None:
        if not self.id or not self.family or not self.spec_version or not self.map_type:
            raise ValueError("纹理资源 id/family/spec_version/map_type 不得为空")
        if self.width <= 0 or self.height <= 0 or self.channels not in (1, 3):
            raise ValueError("纹理资源尺寸或通道数非法")
        if len(self.bytes) != self.width * self.height * self.channels:
            raise ValueError("纹理资源字节长度与尺寸/通道数不符")
        if self.encoding != "R8" and self.encoding != "RGB8":
            raise ValueError(f"未知纹理编码: {self.encoding}")
        if self.encoding == "R8" and self.channels != 1:
            raise ValueError("R8 纹理必须是单通道")
        if self.encoding == "RGB8" and self.channels != 3:
            raise ValueError("RGB8 纹理必须是三通道")
        if self.color_space not in {"srgb", "linear"}:
            raise ValueError(f"未知纹理颜色空间: {self.color_space}")
        if self.tile_size_m <= 0:
            raise ValueError("纹理 tile_size_m 必须为正数")


@dataclass(frozen=True, slots=True)
class TextureFamilySpec:
    """一个纹理族版本的生成参数。"""

    family: str
    spec_version: str
    tile_size_m: float
    maps: tuple[tuple[str, int, int, str, str, int], ...]


Generator = Callable[[TextureFamilySpec], tuple[TextureMap, ...]]


def _fingerprint(resource: TextureMap | tuple[str, str, str, int, int, bytes]) -> str:
    if isinstance(resource, TextureMap):
        family, version, map_type = resource.family, resource.spec_version, resource.map_type
        width, height, data = resource.width, resource.height, resource.bytes
    else:
        family, version, map_type, width, height, data = resource
    digest = hashlib.sha256()
    for value in (family, version, map_type):
        encoded = value.encode("utf-8")
        digest.update(struct.pack(">I", len(encoded)))
        digest.update(encoded)
    digest.update(struct.pack(">II", width, height))
    digest.update(data)
    return digest.hexdigest()


def _resource(spec: TextureFamilySpec, map_type: str, data: np.ndarray, color_space: str, encoding: str) -> TextureMap:
    if data.dtype != np.uint8 or (encoding == "R8" and data.ndim != 2) or (encoding == "RGB8" and data.ndim != 3):
        raise ValueError("纹理生成器必须输出 uint8 二维/三维数组")
    height, width = data.shape[:2]
    channels = 1 if data.ndim == 2 else data.shape[2]
    packed = data.tobytes(order="C")
    identity = (spec.family, spec.spec_version, map_type, width, height, packed)
    return TextureMap(
        id=f"surface/{spec.family}/{spec.spec_version}/{map_type}",
        family=spec.family,
        spec_version=spec.spec_version,
        map_type=map_type,
        width=width,
        height=height,
        encoding=encoding,
        color_space=color_space,
        channels=channels,
        bytes=packed,
        fingerprint=_fingerprint(identity),
        tile_size_m=spec.tile_size_m,
    )


def _hash2i(x: np.ndarray, y: np.ndarray, seed: int) -> np.ndarray:
    """逐像素移植 JS ``hash2i``，所有中间结果按 uint32 截断。"""
    h = (x.astype(np.int64) * 374761393 + y.astype(np.int64) * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)).astype(np.float64)) / 4294967296.0


def _value_noise(x: np.ndarray, y: np.ndarray, seed: int) -> np.ndarray:
    """值噪声：唯一网格角点哈希查表 + 双线性 smoothstep 插值。

    哈希只在角点坐标的唯一网格上求值一次（本模块各纹理族频率低、角点域
    远小于像素域——如 2048² 画布上最高频 octave 也只有数百个角点），像素侧
    经 fancy-index 取四角哈希后插值。与逐像素哈希路径位级一致：哈希公式/
    dtype 不变，插值表达式逐项相同（``xf = x - floor(x)`` 与 ``x - int64(floor(x))``
    在坐标 < 2^53 时同为精确 float64 减法）——指纹断言（tests）锁死该等价性。
    """
    xi = np.floor(x)
    yi = np.floor(y)
    xf = x - xi
    yf = y - yi
    xi = xi.astype(np.int64)
    yi = yi.astype(np.int64)
    x_lo, x_hi = int(xi.min()), int(xi.max())
    y_lo, y_hi = int(yi.min()), int(yi.max())
    gx = np.arange(x_lo, x_hi + 2, dtype=np.int64)
    gy = np.arange(y_lo, y_hi + 2, dtype=np.int64)
    table = _hash2i(gx[None, :], gy[:, None], seed)
    col = xi - x_lo
    row = yi - y_lo
    tl = table[row, col]
    tr = table[row, col + 1]
    bl = table[row + 1, col]
    br = table[row + 1, col + 1]
    u = xf * xf * (3.0 - 2.0 * xf)
    v = yf * yf * (3.0 - 2.0 * yf)
    return tl + (tr - tl) * u + (bl - tl) * v + (tl - tr - bl + br) * u * v


def _fbm(x: np.ndarray, y: np.ndarray, seed: int, octaves: int) -> np.ndarray:
    result = np.zeros_like(x, dtype=np.float64)
    amplitude = 0.5
    norm = 0.0
    for octave in range(octaves):
        result += amplitude * _value_noise(x, y, seed + octave * 101)
        norm += amplitude
        x *= 2.0
        y *= 2.0
        amplitude *= 0.5
    return result / norm


def _mulberry32(seed: int) -> Callable[[], float]:
    value = seed & 0xFFFFFFFF

    def random() -> float:
        nonlocal value
        value = (value + 0x6D2B79F5) & 0xFFFFFFFF
        t = ((value ^ (value >> 15)) * (1 | value)) & 0xFFFFFFFF
        t = (t + (((t ^ (t >> 7)) * (61 | t)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        t ^= (t + (((t ^ (t >> 14)) * (1 | t)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return (t & 0xFFFFFFFF) / 4294967296.0

    return random


def _paper_scratches(value: np.ndarray, seed: int) -> None:
    """划痕层（issue #1416）：每瓦少量随机走向暗线，宽 1~3px（0.4~1.3mm）、
    乘性暗度 1~3%（上限按票面 ≤3%）。

    普通纸面上的细划痕（实拍基准：0.9m 视场内 1~2 条明显长痕 + 若干短痕；
    #1416 主代理裁决 A1：6 条/瓦 + 长上限 0.75 tile——「克制」的语义是幅度
    克制（暗度上限不破）而非稀疏不可见）——中心随机、方向均匀、长 0.15~0.75
    tile。同一条划痕内同一像素只乘一次（逐 lane 取整后 np.unique 去重再整体
    应用，避免 lane 交界像素被乘两次越过 3% 上限）；两条划痕交叉处允许叠加。
    边邻 tile 不环绕（与浅渍同语义，瓦内贴边截止）。原地修改 uint8 数组。
    """
    size = value.shape[0]
    rand = _mulberry32(seed)
    for _ in range(round(size / 341)):
        x0, y0 = rand() * size, rand() * size
        angle = rand() * math.tau
        length = (0.15 + 0.60 * rand()) * size
        width = 1 + round(rand() * 2)
        depth = 0.01 + 0.02 * rand()
        ux, uy = math.cos(angle), math.sin(angle)
        perp_dx, perp_dy = -uy, ux
        half = (width - 1) / 2.0
        offsets = np.linspace(-half, half, width) if width > 1 else np.zeros(1)
        xs = x0 + ux * np.arange(max(1, int(length)), dtype=np.float64)
        ys = y0 + uy * np.arange(max(1, int(length)), dtype=np.float64)
        lanes = [
            np.clip(np.round(ys + perp_dy * off).astype(np.int64), 0, size - 1) * size
            + np.clip(np.round(xs + perp_dx * off).astype(np.int64), 0, size - 1)
            for off in offsets
        ]
        linear = np.unique(np.concatenate(lanes))
        vy, vx = np.divmod(linear, size)
        value[vy, vx] = np.clip(np.rint(value[vy, vx].astype(np.float64) * (1.0 - depth)), 0, 255).astype(np.uint8)


def _paper_dirt(value: np.ndarray, seed: int) -> None:
    """脏污点层（issue #1416）：低密度深色微斑——每瓦 ~80 点（≈1 点/25px，0.9m
    瓦），半径 0.5~1.5px（0.2~0.7mm），乘性暗度 3~8%。

    软边高斯衰减 + 紧支撑窗口与浅渍同一模式（_STAIN_CUTOFF_D 边界外
    float64 乘法恒等，窗口化更新位级安全）。最暗点 255×(1−0.08)≈235 仍在灰白区
    （HSV 低饱和，六色检出安全域）；检出闸吃紧时降暗度不降密度（点数决定
    「使用痕迹」观感）。原地修改 uint8 数组。
    """
    size = value.shape[0]
    rand = _mulberry32(seed)
    for _ in range(size // 25):
        cx, cy = rand() * size, rand() * size
        rx = 0.5 + rand() * 1.0
        ry = rx * (0.7 + rand() * 0.6)
        depth = 0.03 + rand() * 0.05
        sx, sy = max(rx, 1.0), max(ry, 1.0)
        j0 = max(int(cx - _STAIN_CUTOFF_D * sx), 0)
        j1 = min(int(cx + _STAIN_CUTOFF_D * sx) + 1, size)
        i0 = max(int(cy - _STAIN_CUTOFF_D * sy), 0)
        i1 = min(int(cy + _STAIN_CUTOFF_D * sy) + 1, size)
        window_yy, window_xx = np.mgrid[i0:i1, j0:j1]
        distance = ((window_xx - cx) / sx) ** 2 + ((window_yy - cy) / sy) ** 2
        spot = np.exp(-distance * 2.0) * depth
        value[i0:i1, j0:j1] = np.clip(np.rint(value[i0:i1, j0:j1].astype(np.float64) * (1.0 - spot)), 0, 255).astype(
            np.uint8
        )


def _paper(spec: TextureFamilySpec) -> tuple[TextureMap, ...]:
    """paper 族生成器：v2（issue #1416）= v1 基底（纤维颗粒 ±2% + 低频斑驳 ±2.5%
    + 径向浅渍，参数/种子逐位不变）+ 三层层瑕疵——细划痕（≤3%）、脏污点
    （低密度微斑）、roughness 低频不均（±0.08@8/瓦）；v1 分支函数体与注册 v2 前
    逐位一致（v1 golden 锁定）。瑕疵种子 140/141/142，与 paper 基底 7/38/8/84、
    steel 21/22、foam 9/10/12 不重叠。
    """
    albedo_size, roughness_size = spec.maps[0][1], spec.maps[1][1]
    yy, xx = np.mgrid[0:albedo_size, 0:albedo_size]
    grain = _fbm(xx / (albedo_size / 3.0), yy / (albedo_size / 3.0), 7, 2) - 0.5
    mottle = _fbm(xx / (albedo_size / 28.0), yy / (albedo_size / 28.0), 38, 4) - 0.5
    value = np.clip(np.rint(255.0 * (1.0 + grain * 0.04 + mottle * 0.05)), 0, 255).astype(np.uint8)
    # 低透明度径向浅渍，保持旧 JS 生成器的种子与数量语义。
    # 渍是紧支撑的：归一化距离 d > _STAIN_CUTOFF_D 时 stain·0.53 < 2⁻⁵⁴，
    # float64 中 1.0 - s 舍入为精确 1.0、乘法恒等、rint/clip/uint8 原样通过
    # ——窗口外像素位级不变，只需更新椭圆窗口内的像素（指纹不变的前提）。
    rand = _mulberry32(84)
    for _ in range(round(albedo_size / 128)):
        cx, cy = rand() * albedo_size, rand() * albedo_size
        rx = (0.01 + rand() * 0.05) * albedo_size
        ry = rx * (0.4 + rand() * 0.6)
        alpha = 0.02 + rand() * 0.03
        sx, sy = max(rx, 1.0), max(ry, 1.0)
        j0 = max(int(cx - _STAIN_CUTOFF_D * sx), 0)
        j1 = min(int(cx + _STAIN_CUTOFF_D * sx) + 1, albedo_size)
        i0 = max(int(cy - _STAIN_CUTOFF_D * sy), 0)
        i1 = min(int(cy + _STAIN_CUTOFF_D * sy) + 1, albedo_size)
        window_xx, window_yy = xx[i0:i1, j0:j1], yy[i0:i1, j0:j1]
        distance = ((window_xx - cx) / sx) ** 2 + ((window_yy - cy) / sy) ** 2
        stain = np.exp(-distance * 2.0) * alpha
        value[i0:i1, j0:j1] = np.clip(
            np.rint(value[i0:i1, j0:j1].astype(np.float64) * (1.0 - stain * 0.53)), 0, 255
        ).astype(np.uint8)

    if spec.spec_version == "v2":
        _paper_scratches(value, 140)
        _paper_dirt(value, 141)

    yy, xx = np.mgrid[0:roughness_size, 0:roughness_size]
    scale = roughness_size / 64.0
    roughness = np.clip(
        np.rint(np.clip(0.7 + (_fbm(xx / scale, yy / scale, 8, 3) - 0.5) * 0.24, 0.0, 1.0) * 255.0),
        0,
        255,
    ).astype(np.uint8)
    if spec.spec_version == "v2":
        # 低频光泽不均（±0.08 @ 8 周期/瓦 ≈11cm 尺度，种子 142）：v1 粗糙度
        # 之上叠加，效值域 [0.5, 0.9]，不触 clip 死区
        low_scale = roughness_size / 8.0
        roughness = np.clip(
            np.rint(
                np.clip(
                    roughness.astype(np.float64) / 255.0 + (_fbm(xx / low_scale, yy / low_scale, 142, 2) - 0.5) * 0.16,
                    0.0,
                    1.0,
                )
                * 255.0
            ),
            0,
            255,
        ).astype(np.uint8)
    return (
        _resource(spec, "albedo", value[:, :, None].repeat(3, axis=2), "srgb", "RGB8"),
        _resource(spec, "roughness", roughness, "linear", "R8"),
    )


def _steel(spec: TextureFamilySpec) -> tuple[TextureMap, ...]:
    size = spec.maps[0][1]
    yy, xx = np.mgrid[0:size, 0:size]
    scale = size / 48.0
    albedo_value = np.clip(np.rint(255.0 * (1.0 + (_fbm(xx / scale, yy / scale, 21, 3) - 0.5) * 0.04)), 0, 255).astype(
        np.uint8
    )
    height_scale = size / 2.5
    height = _fbm(xx / height_scale, yy / height_scale, 22, 3)
    dx = np.roll(height, -1, axis=1) - np.roll(height, 1, axis=1)
    dy = np.roll(height, -1, axis=0) - np.roll(height, 1, axis=0)
    strength = 0.18
    inv_len = 1.0 / np.sqrt((dx * strength) ** 2 + (dy * strength) ** 2 + 1.0)
    normal = (
        np.stack(
            (
                np.rint(((-dx * strength * inv_len) * 0.5 + 0.5) * 255.0),
                np.rint(((dy * strength * inv_len) * 0.5 + 0.5) * 255.0),
                np.rint((inv_len * 0.5 + 0.5) * 255.0),
            ),
            axis=2,
        )
        .clip(0, 255)
        .astype(np.uint8)
    )
    return (
        _resource(spec, "albedo", albedo_value[:, :, None].repeat(3, axis=2), "srgb", "RGB8"),
        _resource(spec, "normal", normal, "linear", "RGB8"),
    )


def _print_mottle(spec: TextureFamilySpec) -> tuple[TextureMap, ...]:
    """打印斑驳调制图（issue #1417：槽色块/方块贴纸的打印质感）。

    实拍基准（tests/embodied_agent/data/pack4_task2/photos/00_20260801113939064.jpg）
    槽位色块是打印色：轻微斑驳 + 纸纹、饱和度偏低（饱和度基准不动——本纹理只做
    乘性调制，色相/饱和度数学不变：sRGB 等比缩放时 HSV 色相与饱和度不变式成立，
    六色检出契约兜底）。双尺度合成：

    - 打印斑驳（cm 级）：fbm 4 周期/tile（30mm 贴片 ≈7.5mm 斑块，种子 163、
      3 octave），乘性 ±2%；
    - 纸纹细颗粒：fbm 36 周期/tile（≈0.8mm，种子 161、2 octave），乘性 ±1%；

    总幅 ≤±3%（±1% + ±2%，票面红线；两 fbm 独立，典型合成幅值 ≈±1.5%），灰度
    中值 1.0 附近（值域 [247, 255] = 255×(1±0.03) 取整后截断）。种子 161/163
    与既有族（paper 7/38/8/84/140/141/142、steel 21/22、foam 9/10/12）不重叠；
    全段确定性，双端共享同一份字节（ADR 0027）。

    注意（S-P2-1）：本族 tile_size_m=0.9 为**登记名义值**——无 surface binding，
    实际空间尺度 = 贴片/槽块边长 × repeat 恒 1.0（30mm 贴片一瓦盖满 → 斑驳
    ≈7.5mm/斑块），与 0.9m 登记值无换算关系；禁止按表面族口径由 tile_size_m 推
    repeat（0.03/0.9≈0.033 会把斑块尺度静默放大 30 倍、双端不一致）。
    """
    size = spec.maps[0][1]
    yy, xx = np.mgrid[0:size, 0:size]
    fine = _fbm(xx / (size / 36.0), yy / (size / 36.0), 161, 2) - 0.5
    mottle = _fbm(xx / (size / 4.0), yy / (size / 4.0), 163, 3) - 0.5
    value = np.clip(np.rint(255.0 * (1.0 + fine * 0.02 + mottle * 0.04)), 0, 255).astype(np.uint8)
    return (_resource(spec, "albedo", value[:, :, None].repeat(3, axis=2), "srgb", "RGB8"),)


def _normalized_fbm(x: np.ndarray, y: np.ndarray, seed: int, octaves: int, std: float) -> np.ndarray:
    """fbm → 零均值/目标 std 场。

    fbm 天然值域远窄于 [-0.5, 0.5]（std≈0.1），「±幅值」是永不到达的名义峰值
    （2026-09 渲染对齐真机实测：未归一化时名义 ±9% 实际 rel_std 仅 1.2%，近距
    机位视觉上等同平涂）——必须归一化到目标方差再合成，验收用渲染成图的块顶
    实测方差而非纹理字节方差（渲染链会衰减对比度）。
    """
    field = _fbm(x, y, seed, octaves)
    return (field - field.mean()) / field.std() * std


def _gaussian_blur(field: np.ndarray, sigma: float) -> np.ndarray:
    """可分离高斯柔化（reflect 边界）——纹理锐度控制。

    真机近拍的斑驳是相机离焦柔化的软斑（data/real 22:30 帧），针孔渲染配
    硬边 fbm 会「锐度过高」——生成侧按真机观感柔化，而不是在渲染链加后处理
    （红线 6：不引入风格化后处理）。柔化后 std 被压窄，调用方负责再归一化。
    """
    radius = max(1, round(sigma * 3))
    t = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (t / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(field, radius, mode="reflect")
    # 水平 → 垂直两次 1D 卷积（valid 段恰回原尺寸）
    horizontal = np.apply_along_axis(lambda row: np.convolve(row, kernel, mode="valid"), 1, padded)
    vertical = np.apply_along_axis(lambda col: np.convolve(col, kernel, mode="valid"), 0, horizontal)
    return vertical


def _print_mottle_v2(spec: TextureFamilySpec) -> tuple[TextureMap, ...]:
    """print_mottle v2（2026-09 渲染对齐真机）：斑驳增强 + 半光膜微表面三件套。

    真机参照（data/real 00_20260921223008020074.jpeg 叠放近拍、
    00_20260921221618192471.jpeg / 00_20260921221921924561.jpeg 表面不平反光帧）：
    块顶贴纸是**覆膜半光打印件**——近拍呈明暗对称细砂斑驳（块顶实测
    rel_std≈19% 含受光梯度，纯纹理口径 ≈10~15%，最暗斑 ≈0.7×均值），且高光
    随相机高度/视角移动（微表面镜面的角度相关反射）。v1 的 ≤±3% 低幅斑驳在
    近拍机位等同平涂、且三管线贴纸均为纯漫反射（缎面高光天然缺席），无法复现。

    三张图（乘性语义与表面族一致：标量 × 贴图，glTF/three/native 同口径；合成
    场均经高斯柔化 σ=1.0~1.2px 再归一化——真机近拍斑块是相机离焦软斑，硬边
    fbm 在针孔渲染下锐度过高（2026-09-24 用户评审），柔化后按目标 std 补回
    方差，锐度降而 rel_std 不变）：

    - albedo：亮底暗斑型双尺度斑驳——斑块 fbm 14 周期/tile（30mm 贴片 ≈2.1mm
      虫状暗斑，种子 211、3 octave，std 10%）+ 细砂 fbm 72 周期/tile（≈0.4mm，
      种子 213、2 octave，std 4.5%）；基准 0.985、正端截断 → 分布暗尾偏斜
      （真机形态 = 亮底 + 暗斑 + 镜面亮点，亮部细闪由镜面通道承担不归 albedo），
      暗尾 ≈0.7×均值贴真机；乘性等比缩放的 HSV 色相/饱和度不变式同 v1（六色
      检出契约兜底）；
    - roughness：半光膜基值 0.80（贴纸标量 roughness 0.62 相乘 → 有效 ≈0.50
      缎面——初版 0.75×0.55≈0.41 把深色系块顶洗出色域：绿块顶实测 S=79 贴
      检测门 S≥80 挂锁色测试，九色锁色是硬红线，光泽强度让位检出），微起伏
      fbm 64 周期/tile（种子 215、2 octave，std 0.15——高光细闪的物理来源）
      + 涂布不匀低频 fbm 6 周期/tile（种子 217、2 octave，std 0.05——光泽带
      宽幅渐变），截断 [0.3, 1.0]；
    - normal：微起伏法线（steel 族同法：fbm 高度场 48 周期/tile ≈0.6mm、
      种子 219、3 octave，中心差分 + strength 0.12）——贴纸贴膜不平的凹凸感，
      高光斑随视角/高度移动的另一个物理来源。

    种子 211~219 与既有族（paper 7/38/8/84/140/141/142、steel 21/22、foam
    9/10/12、mottle v1 161/163）不重叠；全段确定性，双端共享同一份字节
    （ADR 0027）。tile_size_m 名义登记值语义同 v1（S-P2-1：无 surface binding，
    贴片一瓦盖满 repeat 恒 1.0，禁止按表面族口径推 repeat）。
    """
    albedo_size, roughness_size, normal_size = (spec.maps[0][1], spec.maps[1][1], spec.maps[2][1])

    yy, xx = np.mgrid[0:albedo_size, 0:albedo_size]
    mottle = _normalized_fbm(xx / (albedo_size / 14.0), yy / (albedo_size / 14.0), 211, 3, 0.10)
    fine = _normalized_fbm(xx / (albedo_size / 72.0), yy / (albedo_size / 72.0), 213, 2, 0.045)
    # 真机近拍斑块是离焦软斑——合成场高斯柔化（σ=1.0px）再归一化补回方差，
    # 锐度降一档而 rel_std 不变（2026-09-24 用户评审：初版锐度过高）
    field = _gaussian_blur(mottle + fine, 1.0)
    field = (field - field.mean()) / field.std() * 0.105
    value = np.clip(np.rint(255.0 * (0.985 + field)), 0, 255).astype(np.uint8)

    yy, xx = np.mgrid[0:roughness_size, 0:roughness_size]
    micro = _normalized_fbm(xx / (roughness_size / 64.0), yy / (roughness_size / 64.0), 215, 2, 0.15)
    low = _normalized_fbm(xx / (roughness_size / 6.0), yy / (roughness_size / 6.0), 217, 2, 0.05)
    field = _gaussian_blur(micro + low, 1.2)
    field = (field - field.mean()) / field.std() * 0.14
    roughness = np.clip(np.rint(np.clip(0.80 + field, 0.3, 1.0) * 255.0), 0, 255).astype(np.uint8)

    yy, xx = np.mgrid[0:normal_size, 0:normal_size]
    height = _gaussian_blur(_fbm(xx / (normal_size / 48.0), yy / (normal_size / 48.0), 219, 3), 1.0)
    dx = np.roll(height, -1, axis=1) - np.roll(height, 1, axis=1)
    dy = np.roll(height, -1, axis=0) - np.roll(height, 1, axis=0)
    strength = 0.09
    inv_len = 1.0 / np.sqrt((dx * strength) ** 2 + (dy * strength) ** 2 + 1.0)
    normal = (
        np.stack(
            (
                np.rint(((-dx * strength * inv_len) * 0.5 + 0.5) * 255.0),
                np.rint(((dy * strength * inv_len) * 0.5 + 0.5) * 255.0),
                np.rint((inv_len * 0.5 + 0.5) * 255.0),
            ),
            axis=2,
        )
        .clip(0, 255)
        .astype(np.uint8)
    )
    return (
        _resource(spec, "albedo", value[:, :, None].repeat(3, axis=2), "srgb", "RGB8"),
        _resource(spec, "roughness", roughness, "linear", "R8"),
        _resource(spec, "normal", normal, "linear", "RGB8"),
    )


def _foam(spec: TextureFamilySpec) -> tuple[TextureMap, ...]:
    """泡沫板膜面（issue #1415：细颗粒 + 低频光泽斑驳）。

    对标真机实拍定稿（#1415 同机位对比迭代）：近白膜面细砂颗粒（中高频 fbm
    小幅值）+ 膜面涂布不匀形成的宽幅明暗斑（低频 fbm）；roughness map 均值
    0.90±0.35（实测全域 189~255/255）——档案 scalar 0.55 与之相乘后有效粗糙度
    ≈0.55×(0.74~1.0)=0.41~0.55，与 clearcoat 低粗糙度（0.6/0.1）共同形成
    实拍中的光泽带渐变（均值档不出现 cm 级花斑，经 5 变体诊断矩阵选型）。
    全段确定性种子（与 paper/steel 种子集不重叠），双端共享同一字节。
    """
    albedo_size, roughness_size = spec.maps[0][1], spec.maps[1][1]
    yy, xx = np.mgrid[0:albedo_size, 0:albedo_size]
    grain = _fbm(xx / (albedo_size / 48.0), yy / (albedo_size / 48.0), 9, 2) - 0.5
    mottle = _fbm(xx / (albedo_size / 20.0), yy / (albedo_size / 20.0), 10, 2) - 0.5
    value = np.clip(np.rint(255.0 * (1.0 + grain * 0.04 + mottle * 0.04)), 0, 255).astype(np.uint8)
    yy, xx = np.mgrid[0:roughness_size, 0:roughness_size]
    scale = roughness_size / 10.0
    roughness = np.clip(
        np.rint(np.clip(0.9 + (_fbm(xx / scale, yy / scale, 12, 2) - 0.5) * 0.35, 0.0, 1.0) * 255.0),
        0,
        255,
    ).astype(np.uint8)
    return (
        _resource(spec, "albedo", value[:, :, None].repeat(3, axis=2), "srgb", "RGB8"),
        _resource(spec, "roughness", roughness, "linear", "R8"),
    )


_SPECS: dict[tuple[str, str], TextureFamilySpec] = {
    ("paper", "v1"): TextureFamilySpec(
        "paper",
        "v1",
        TEXTURE_TILE_SIZE_M,
        (("albedo", 2048, 2048, "RGB8", "srgb", 3), ("roughness", 1024, 1024, "R8", "linear", 1)),
    ),
    ("paper", "v2"): TextureFamilySpec(
        "paper",
        "v2",
        TEXTURE_TILE_SIZE_M,
        (("albedo", 2048, 2048, "RGB8", "srgb", 3), ("roughness", 1024, 1024, "R8", "linear", 1)),
    ),
    ("steel", "v1"): TextureFamilySpec(
        "steel",
        "v1",
        TEXTURE_TILE_SIZE_M,
        (("albedo", 1024, 1024, "RGB8", "srgb", 3), ("normal", 1024, 1024, "RGB8", "linear", 3)),
    ),
    ("foam", "v1"): TextureFamilySpec(
        "foam",
        "v1",
        TEXTURE_TILE_SIZE_M,
        (("albedo", 2048, 2048, "RGB8", "srgb", 3), ("roughness", 1024, 1024, "R8", "linear", 1)),
    ),
    ("print_mottle", "v1"): TextureFamilySpec(
        # 名义 tile_size_m=0.9（S-P2-1 语义陷阱声明）：本族无表面 binding，实际
        # 空间尺度 = 贴片/槽块边长 × repeat 恒 1.0——禁止按表面族口径推 repeat
        "print_mottle",
        "v1",
        TEXTURE_TILE_SIZE_M,
        (("albedo", 512, 512, "RGB8", "srgb", 3),),
    ),
    ("print_mottle", "v2"): TextureFamilySpec(
        # v2（2026-09 渲染对齐真机）：albedo 增强 + 半光膜 roughness/normal 微表面；
        # tile_size_m 名义登记语义同 v1（S-P2-1）
        "print_mottle",
        "v2",
        TEXTURE_TILE_SIZE_M,
        (
            ("albedo", 512, 512, "RGB8", "srgb", 3),
            ("roughness", 512, 512, "R8", "linear", 1),
            ("normal", 512, 512, "RGB8", "linear", 3),
        ),
    ),
}
_GENERATORS: dict[tuple[str, str], Generator] = {
    ("paper", "v1"): _paper,
    ("paper", "v2"): _paper,
    ("steel", "v1"): _steel,
    ("foam", "v1"): _foam,
    ("print_mottle", "v1"): _print_mottle,
    ("print_mottle", "v2"): _print_mottle_v2,
}

# 方块贴纸/槽色块打印斑驳纹理（issue #1417）：固定场景资源（非 surface 档案
# 纹理——无档案可声明版本，版本冻结点即本常量；ADR 0027 旧版本保留、未知版本
# 拒绝的不变式对本族表现为 v1 原样保留）。经 RenderState.snapshot 无条件注入
# surface_textures 通道下发，双端（WebGL surface_texture 缓存 / OptiX
# texture_descs）按同一 id 消费，与表面档案纹理共享同一份字节。
# v2（2026-09 渲染对齐真机）：albedo 细斑驳 + roughness/normal 半光膜微表面
# （贴纸镜面高光三管线同源）；槽色块只消费 albedo（哑光打印件语义不变）。
BLOCK_PRINT_MOTTLE = ("print_mottle", "v2")
BLOCK_PRINT_MOTTLE_TEXTURE_ID = f"surface/{BLOCK_PRINT_MOTTLE[0]}/{BLOCK_PRINT_MOTTLE[1]}/albedo"
BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID = f"surface/{BLOCK_PRINT_MOTTLE[0]}/{BLOCK_PRINT_MOTTLE[1]}/roughness"
BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID = f"surface/{BLOCK_PRINT_MOTTLE[0]}/{BLOCK_PRINT_MOTTLE[1]}/normal"
# 槽色块打印斑驳（2026-09 渲染对齐真机起与贴纸分叉）：真机槽色块是纸面哑光
# 打印件，v2 增强斑驳对槽色块过强——保持 v1 低幅 albedo（无微表面贴图）
SLOT_PRINT_MOTTLE = ("print_mottle", "v1")
SLOT_PRINT_MOTTLE_TEXTURE_ID = f"surface/{SLOT_PRINT_MOTTLE[0]}/{SLOT_PRINT_MOTTLE[1]}/albedo"


class TextureRegistry:
    """按族/版本选择生成器并缓存不可变资源。"""

    def __init__(self, specs: Mapping[tuple[str, str], TextureFamilySpec] | None = None) -> None:
        self._specs = MappingProxyType(dict(_SPECS if specs is None else specs))
        self._generators: dict[tuple[str, str], Generator] = dict(_GENERATORS)
        self._cache: dict[tuple[str, str], tuple[TextureMap, ...]] = {}

    def register(self, spec: TextureFamilySpec, generator: Generator) -> None:
        key = (spec.family, spec.spec_version)
        if key in self._specs:
            raise ValueError(f"纹理规范已注册: {key}")
        self._specs = MappingProxyType({**self._specs, key: spec})
        self._generators[key] = generator

    def generate(self, family: str, spec_version: str = TEXTURE_SPEC_VERSION) -> tuple[TextureMap, ...]:
        key = (family, spec_version)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        spec = self._specs.get(key)
        generator = self._generators.get(key)
        if spec is None or generator is None:
            raise SimulatorError(f"未知程序纹理规范: family={family!r}, spec_version={spec_version!r}")
        resources = tuple(generator(spec))
        expected = {item[0]: item for item in spec.maps}
        actual = {resource.map_type: resource for resource in resources}
        if set(actual) != set(expected) or len(actual) != len(resources):
            raise SimulatorError(f"纹理生成器输出 map 不匹配: expected={sorted(expected)}, actual={sorted(actual)}")
        for map_type, resource in actual.items():
            _, width, height, encoding, color_space, channels = expected[map_type]
            if (
                resource.family != spec.family
                or resource.spec_version != spec.spec_version
                or resource.width != width
                or resource.height != height
                or resource.encoding != encoding
                or resource.color_space != color_space
                or resource.channels != channels
                or resource.tile_size_m != spec.tile_size_m
                or resource.fingerprint != _fingerprint(resource)
            ):
                raise SimulatorError(f"纹理生成器输出契约不匹配: map_type={map_type!r}")
        self._cache[key] = resources
        return resources

    def specs(self) -> tuple[TextureFamilySpec, ...]:
        return tuple(self._specs.values())


DEFAULT_TEXTURE_REGISTRY = TextureRegistry()


def generate_surface_texture(family: str, spec_version: str = TEXTURE_SPEC_VERSION) -> tuple[TextureMap, ...]:
    """使用默认注册表生成/获取表面纹理资源。"""
    return DEFAULT_TEXTURE_REGISTRY.generate(family, spec_version)
