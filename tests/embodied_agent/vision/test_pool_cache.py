# SPDX-License-Identifier: Apache-2.0
"""PoolResultCache 单元测试（issue #357 子步 2）。

验证缓存 helper 的：key 稳定性、输入变化失效（照片/档案/源码）、原子写
（无临时文件残留、重复写幂等）、损坏容错、同 key 第二次不重复计算。
全部用 tmp_path 隔离，不触碰真实 .pytest_cache。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("cv2")

# tests/embodied_agent/vision 同目录测试设施（prepend import 模式）
from color_testkit import EN_BLUE, EN_GREEN, EN_RED  # noqa: E402
from pool_cache import PoolResultCache, candidate_to_json  # noqa: E402

from embodied_agent.vision.models import ColorCandidate  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402


@pytest.fixture()
def inputs(tmp_path: Path) -> tuple[Path, Path, tuple[Path, ...]]:
    """构造临时输入：照片字节、档案 JSON、一个伪源码文件。"""
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"fake-photo-bytes")
    profile = tmp_path / f"{TARGET_AREA_OBS}.json"
    profile.write_text(json.dumps({"colors": {EN_RED: {"samples": []}}}), encoding="utf-8")
    source = tmp_path / "detector.py"
    source.write_text("# fake source v1", encoding="utf-8")
    return photo, profile, (source,)


def _make_cache(tmp_path: Path, sources: tuple[Path, ...]) -> PoolResultCache:
    return PoolResultCache(cache_dir=tmp_path / "cache", source_files=sources)


def test_key_stable_for_same_inputs(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    assert cache.key_for(photo, profile) == cache.key_for(photo, profile)


def test_key_changes_when_photo_changes(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key_before = cache.key_for(photo, profile)
    photo.write_bytes(b"different-photo-bytes")
    assert cache.key_for(photo, profile) != key_before


def test_key_changes_when_profile_changes(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key_before = cache.key_for(photo, profile)
    profile.write_text(json.dumps({"colors": {EN_RED: {"samples": [{"ranges": []}]}}}), encoding="utf-8")
    assert cache.key_for(photo, profile) != key_before


def test_key_changes_when_source_changes(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key_before = cache.key_for(photo, profile)
    sources[0].write_text("# fake source v2", encoding="utf-8")
    assert cache.key_for(photo, profile) != key_before


def test_second_call_with_same_key_does_not_recompute(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key = cache.key_for(photo, profile)
    calls = 0

    def compute() -> dict:
        nonlocal calls
        calls += 1
        return {
            EN_RED: [
                ColorCandidate(
                    color=EN_RED, center_px=(1.0, 2.0), corners_px=(), area_px=4.0, angle_deg=3.0, quality=None
                )
            ]
        }

    first = cache.load_or_compute(key, compute)
    second = cache.load_or_compute(key, compute)
    assert calls == 1
    assert second == first


def test_write_is_atomic_and_idempotent(tmp_path: Path, inputs):
    """写后无 .tmp 残留；对同 key 重复写（模拟并发 worker 算同一份）幂等。"""
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key = cache.key_for(photo, profile)
    payload = {
        EN_GREEN: [
            ColorCandidate(
                color=EN_GREEN, center_px=(1.0, 2.0), corners_px=(), area_px=1.5, angle_deg=None, quality=None
            )
        ]
    }
    cache.load_or_compute(key, lambda: payload)
    assert cache.path_for(key).exists()
    leftovers = list(cache.path_for(key).parent.glob("*.tmp"))
    assert leftovers == [], f"临时文件残留: {leftovers}"
    again = cache.load_or_compute(key, lambda: payload)  # 命中，不再写
    assert again == payload
    # 并发场景等价物：另一实例对同 key 覆写同内容，落盘 JSON 形态不变
    cache2 = _make_cache(tmp_path, sources)
    assert json.loads(cache2.path_for(key).read_text(encoding="utf-8")) == {
        EN_GREEN: [candidate_to_json(det) for det in payload[EN_GREEN]]
    }


def test_corrupted_cache_triggers_recompute(tmp_path: Path, inputs):
    photo, profile, sources = inputs
    cache = _make_cache(tmp_path, sources)
    key = cache.key_for(photo, profile)
    path = cache.path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ 这不是合法 JSON", encoding="utf-8")
    result = cache.load_or_compute(key, lambda: {EN_BLUE: []})
    assert result == {EN_BLUE: []}
    # 重算后缓存已被修复为合法内容
    assert json.loads(path.read_text(encoding="utf-8")) == {EN_BLUE: []}
