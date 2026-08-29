# SPDX-License-Identifier: Apache-2.0
"""静态前端托管契约：固定名构建产物靠 no-cache 头做缓存破坏。"""

from __future__ import annotations

from pathlib import Path

from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from embodied_agent.gui.static_files import NoCacheStaticFiles


def _make_client(dist: Path) -> TestClient:
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    assets = dist / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "index.js").write_text("console.log(1)", encoding="utf-8")
    app = Starlette(routes=[Mount("/", app=NoCacheStaticFiles(directory=str(dist), html=True), name="frontend")])
    return TestClient(app)


class TestNoCacheHeader:
    """所有静态响应（含 html=True 的根路径 index.html）都带 Cache-Control: no-cache。"""

    def test_static_responses_carry_no_cache(self, tmp_path):
        client = _make_client(tmp_path)
        for path in ("/", "/index.html", "/assets/index.js"):
            resp = client.get(path)
            assert resp.status_code == 200, path
            assert resp.headers["Cache-Control"] == "no-cache", path
