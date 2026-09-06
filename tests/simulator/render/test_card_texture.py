# SPDX-License-Identifier: Apache-2.0
"""任务卡像素契约单测（render/card_texture.py，L0：解码/规范化/占位/指纹数学）。

#960：CardTextureService 是任务卡图片解码/占位/指纹的全仓唯一实现——本文件锁
规范化分支（灰度/BGR/BGRA 白底合成）、坏图抛错、无图占位确定性、像素指纹语义
（同像素不同编码同指纹、跨槽不同）与缓存并发值语义。上传端点行为（422/旧图
保持）由 tests/simulator/test_panel_app.py 覆盖；JS 侧 RGB→RGBA 展开由
tests/simulator/panel_js/card_texture.test.mjs 锁（fixture 手写小像素数组，
不复制本模块解码数学）。
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import pytest

from simulator.render.card_texture import CardTextureService
from simulator.world.errors import SimulatorError


def _encode_png(image: np.ndarray, compression: int = 3) -> bytes:
    ok, buffer = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, compression])
    assert ok
    return buffer.tobytes()


def test_gray_image_expanded_to_rgb() -> None:
    """灰度图扩成 RGB：每像素三通道同值。"""
    encoded = _encode_png(np.full((4, 6), 200, dtype=np.uint8))
    texture = CardTextureService().resolve(1, encoded)
    assert (texture.width, texture.height) == (6, 4)
    assert len(texture.rgb8) == 6 * 4 * 3
    assert texture.rgb8[:3] == bytes([200, 200, 200])


def test_bgr_image_converted_to_rgb() -> None:
    """BGR → RGB 通道交换：BGR (10,20,30) 解出 RGB (30,20,10)。"""
    encoded = _encode_png(np.array([[[10, 20, 30]]], dtype=np.uint8))
    texture = CardTextureService().resolve(1, encoded)
    assert texture.rgb8 == bytes([30, 20, 10])


def test_bgra_composited_over_white_background() -> None:
    """BGRA 白底 straight-alpha 合成：闭式解手算（纯蓝 alpha=128 → RGB (127,127,255)）。"""
    # BGR (255,0,0) = 纯蓝、alpha=128：B=255·0.502+255·0.498=255，G/R=0+255·0.498≈127
    encoded = _encode_png(np.array([[[255, 0, 0, 128]]], dtype=np.uint8))
    texture = CardTextureService().resolve(1, encoded)
    assert texture.rgb8 == bytes([127, 127, 255])


def test_bgra_opaque_and_transparent_extremes() -> None:
    """alpha 两端：不透明保留原色、全透明退纯白。"""
    opaque = CardTextureService().resolve(1, _encode_png(np.array([[[10, 20, 30, 255]]], dtype=np.uint8)))
    assert opaque.rgb8 == bytes([30, 20, 10])
    invisible = CardTextureService().resolve(1, _encode_png(np.array([[[10, 20, 30, 0]]], dtype=np.uint8)))
    assert invisible.rgb8 == bytes([255, 255, 255])


def test_corrupt_image_raises_and_empty_is_placeholder() -> None:
    """非空坏图抛 SimulatorError（不是「无图」）；空/None 是合法占位状态。"""
    service = CardTextureService()
    with pytest.raises(SimulatorError, match="解码失败"):
        service.resolve(1, b"definitely not an image bytes")
    # 合法 PNG 头 + 损坏体同样拒绝
    with pytest.raises(SimulatorError):
        service.validate_upload(1, b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    with pytest.raises(SimulatorError, match="空"):
        service.validate_upload(1, b"")
    # 空/None → 占位卡（212×300 A5 竖版），不抛错
    for empty in (None, b""):
        placeholder = service.resolve(1, empty)
        assert (placeholder.width, placeholder.height) == (212, 300)
        assert len(placeholder.rgb8) == 212 * 300 * 3


def test_placeholder_deterministic_per_slot() -> None:
    """占位卡确定性：同槽两次 resolve 同 fingerprint 同像素；跨槽不同。"""
    service = CardTextureService()
    first = service.resolve(1, None)
    second = service.resolve(1, None)
    assert first.fingerprint == second.fingerprint
    assert first.rgb8 == second.rgb8
    other = service.resolve(2, None)
    assert other.fingerprint != first.fingerprint
    assert other.rgb8 != first.rgb8
    # 不同实例（不同缓存生命周期）也稳定——占位不依赖实例状态
    assert CardTextureService().resolve(1, None).fingerprint == first.fingerprint


def test_same_pixels_different_encoding_share_fingerprint() -> None:
    """像素指纹对规范化像素求值：同图不同 PNG 压缩级别 → 同 fingerprint。"""
    image = np.full((64, 64, 3), (1, 2, 3), dtype=np.uint8)
    fast = CardTextureService().resolve(1, _encode_png(image, compression=0))
    slow = CardTextureService().resolve(1, _encode_png(image, compression=9))
    assert fast.fingerprint == slow.fingerprint
    assert fast.rgb8 == slow.rgb8
    changed = CardTextureService().resolve(1, _encode_png(np.full((64, 64, 3), (9, 9, 9), dtype=np.uint8)))
    assert changed.fingerprint != fast.fingerprint


def test_validate_upload_shares_normalization_with_resolve() -> None:
    """validate_upload 与 resolve 走同一规范化：返回值与 resolve 逐字段相等。"""
    service = CardTextureService()
    encoded = _encode_png(np.full((5, 7, 3), (100, 150, 200), dtype=np.uint8))
    validated = service.validate_upload(2, encoded)
    resolved = service.resolve(2, encoded)
    assert validated == resolved
    assert (validated.width, validated.height) == (7, 5)
    assert validated.rgb8[:3] == bytes([200, 150, 100])


def test_concurrent_resolve_same_encoded_yields_equal_values() -> None:
    """缓存并发：多线程 resolve 同一 encoded 只产出同一值语义（值相等即可，
    不锁解码——至多重复解码一次，产物确定性）。"""
    service = CardTextureService()
    encoded = _encode_png(np.full((32, 32, 3), (33, 66, 99), dtype=np.uint8))
    results: list = []
    lock = threading.Lock()

    def resolve() -> None:
        texture = service.resolve(1, encoded)
        with lock:
            results.append(texture)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: resolve(), range(16)))
    assert len(results) == 16
    assert all(texture == results[0] for texture in results)


def test_cache_does_not_return_mutable_ndarray() -> None:
    """缓存只存不可变值：rgb8 是 bytes（对 bytes 赋值非法），重复命中同一图不产生可写视图。"""
    service = CardTextureService()
    encoded = _encode_png(np.full((3, 3, 3), (7, 8, 9), dtype=np.uint8))
    first = service.resolve(1, encoded)
    second = service.resolve(1, encoded)
    assert isinstance(first.rgb8, bytes)
    assert first is second  # 命中缓存返回同一冻结值对象
    with pytest.raises(TypeError):
        first.rgb8[:3] = b"\x00\x00\x00"  # type: ignore[index]


def test_cache_hits_across_distinct_but_equal_bytes_objects() -> None:
    """快速路径不破坏内容语义（评审 M3 防回归）：同槽「同一 bytes 对象」走引用
    相等快速路径、「内容相同的新 bytes 对象」走 sha256 路径——两者都命中缓存
    返回同一值对象（引用比较只是加速，不是身份判断）。"""
    service = CardTextureService()
    image = np.full((4, 4, 3), (11, 22, 33), dtype=np.uint8)
    first = service.resolve(1, _encode_png(image))
    distinct = _encode_png(image)  # 新 bytes 对象、内容相同（非同一引用）
    assert service.resolve(1, distinct) is first


def test_resolution_does_not_mutate_slot_for_same_image_other_slot() -> None:
    """缓存键含槽位：同图不同槽各自返回正确 slot_index 的值对象。"""
    service = CardTextureService()
    encoded = _encode_png(np.full((2, 2, 3), (1, 1, 1), dtype=np.uint8))
    slot1 = service.resolve(1, encoded)
    slot2 = service.resolve(2, encoded)
    assert slot1.slot_index == 1 and slot2.slot_index == 2
    assert slot1.fingerprint == slot2.fingerprint  # 指纹不含槽（像素身份）
