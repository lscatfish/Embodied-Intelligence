# SPDX-License-Identifier: Apache-2.0
"""人工高度档案 REST 契约（issue #1364）：真实 ProfileStore，仅替换 HTTP 容器。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.height.profile import BLOCK_HEIGHT_COLORS, ManualHeightProfileStore
from embodied_agent.gui.api.assembly_heights import create_assembly_heights_router

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import assembly_heights  # noqa: E402

_FRONTEND_API = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src" / "api.js"


@pytest.fixture
def heights_client(tmp_path, make_client):
    """真实 ProfileStore（tmp_path）+ HTTP 容器装配（conftest 工厂，#683）。"""

    def _make():
        store = ManualHeightProfileStore(tmp_path / "assembly" / "manual_block_heights.json")
        return make_client(create_assembly_heights_router(store), prefix="/api"), store

    return _make


def _all_null() -> dict:
    return {color: None for color in BLOCK_HEIGHT_COLORS}


def test_get_returns_full_nine_key_template(heights_client):
    client, _store = heights_client()

    response = client.get("/api/assembly/heights")

    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 1
    assert body["heights_mm"] == _all_null()
    assert set(body["heights_mm"]) == set(BLOCK_HEIGHT_COLORS)


def test_put_saves_full_profile_and_bumps_revision(heights_client):
    client, store = heights_client()

    saved = client.put("/api/assembly/heights", json=assembly_heights(heights_mm={"RED": 30.5, "CYAN": 28.2}))

    assert saved.status_code == 200
    body = saved.json()
    assert body["revision"] == 2
    assert body["heights_mm"]["RED"] == 30.5
    assert body["heights_mm"]["CYAN"] == 28.2
    assert body["heights_mm"]["BROWN"] is None
    # 落盘可复读：GET 与 store 读盘口径一致
    assert client.get("/api/assembly/heights").json()["heights_mm"]["RED"] == 30.5
    assert store.load().heights_mm == {"RED": 30.5, "CYAN": 28.2}


def test_revision_conflict_returns_409_without_overwriting(heights_client):
    client, store = heights_client()

    response = client.put(
        "/api/assembly/heights", json=assembly_heights(expected_revision=99, heights_mm={"RED": 30.5})
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {"reason": "revision_conflict", "current_revision": 1}
    assert store.load().revision == 1
    assert store.load().heights_mm == {}


def test_incomplete_nine_colors_rejected_400(heights_client):
    client, store = heights_client()

    partial = _all_null()
    del partial["RED"]
    body = assembly_heights()
    body["heights_mm"] = partial
    response = client.put("/api/assembly/heights", json=body)

    assert response.status_code == 400
    assert "RED" in response.json()["detail"]
    assert store.load().revision == 1


def test_invalid_value_rejected_400(heights_client):
    client, store = heights_client()
    for bad in (0, -1, -5.0):
        response = client.put("/api/assembly/heights", json=assembly_heights(heights_mm={"RED": bad}))
        assert response.status_code == 400
        assert store.load().revision == 1


def test_unknown_color_key_rejected_400(heights_client):
    client, store = heights_client()

    with_bad = assembly_heights()
    with_bad["heights_mm"]["FOO"] = 30.0
    response = client.put("/api/assembly/heights", json=with_bad)

    assert response.status_code == 400
    assert "未知键" in response.json()["detail"]
    assert store.load().revision == 1


def test_string_numeric_rejected_400(heights_client):
    """字符串数字不得静默转成数值保存（#1340 §四.9 非法值拒绝）。"""
    client, store = heights_client()

    with_str = assembly_heights()
    with_str["heights_mm"]["RED"] = "30"
    response = client.put("/api/assembly/heights", json=with_str)

    assert response.status_code == 400
    assert store.load().revision == 1


def test_malformed_payload_400(heights_client):
    client, store = heights_client()

    response = client.put("/api/assembly/heights", json={"expected_revision": "x", "heights_mm": _all_null()})
    assert response.status_code == 400


def test_frontend_assembly_heights_api_matches_rest_contract():
    source = _FRONTEND_API.read_text(encoding="utf-8")

    assert "getAssemblyHeights: () => request('GET', '/assembly/heights')" in source
    assert "request('PUT', '/assembly/heights'" in source
    assert "expected_revision: expectedRevision" in source
    assert "heights_mm: heightsMm" in source
