# SPDX-License-Identifier: Apache-2.0
"""图片端点 ETag 条件请求测试：缓存正确性走 HTTP 语义，不依赖文件名唯一性。"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(config, make_app):
    """mock gui + 共享配置/装配工厂（issue #683）。

    旧版 module 作用域 + 「create_router 只能调一次」注释已过时——create_router
    现每次调用新建 APIRouter，function 作用域逐测试隔离更干净。
    """
    image_dir = Path(config.image_dir)
    (image_dir / "00_test.jpeg").write_bytes(b"\xff\xd8\xff-img-v1")
    app = make_app(MagicMock(), config)
    return TestClient(app), image_dir


class TestImageETag:
    def test_200_with_etag_and_no_cache(self, client):
        c, _ = client
        resp = c.get("/api/images/00_test.jpeg")
        assert resp.status_code == 200
        assert resp.content == b"\xff\xd8\xff-img-v1"
        assert resp.headers["etag"]
        assert resp.headers["cache-control"] == "no-cache"

    def test_matching_if_none_match_returns_304(self, client):
        c, _ = client
        etag = c.get("/api/images/00_test.jpeg").headers["etag"]
        resp = c.get("/api/images/00_test.jpeg", headers={"If-None-Match": etag})
        assert resp.status_code == 304
        assert not resp.content  # 未变化：几十字节头部了事，不重传 2.7MB

    def test_stale_etag_returns_200_with_new_content(self, client):
        c, image_dir = client
        path = image_dir / "00_test.jpeg"

        # 覆写前真实 etag：旧内容的条件请求凭证（缓存失效路径的基线）
        etag_old = c.get("/api/images/00_test.jpeg").headers["etag"]

        # 同名文件覆写新内容（文件名唯一性约定之外的场景也必须正确刷新）
        path.write_bytes(b"\xff\xd8\xff-img-v2")
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 1))
        etag_new = c.get("/api/images/00_test.jpeg").headers["etag"]

        # 内容/时间已变，etag 必须失效；恒定或 size-only etag 回归会在此失败
        assert etag_new != etag_old
        # 旧 etag 条件请求 → 200 回新内容（etag 未失效则 304 旧图，浏览器永久旧图）
        resp = c.get("/api/images/00_test.jpeg", headers={"If-None-Match": etag_old})
        assert resp.status_code == 200
        assert resp.content == b"\xff\xd8\xff-img-v2"

        # 同状态内重复请求 etag 稳定（内容一致则 etag 稳定）
        assert c.get("/api/images/00_test.jpeg").headers["etag"] == etag_new

    def test_missing_image_404(self, client):
        c, _ = client
        assert c.get("/api/images/nope.jpeg").status_code == 404


class TestImagePathSafety:
    """/api/images/{filename} 路径归一化与越界拒绝（issue #1064）。

    Windows 下 `\\` 是路径分隔符：`..\\` 可逐级上跳、带盘符的绝对路径可直接重置
    pathlib 拼接，裸拼接会把「只能看比赛图片」的端点放大为任意文件读取。越界
    一律 404（与「图片不存在」同语义，不泄露越界事实），合法文件名不受影响。
    """

    @pytest.fixture
    def secret(self, client):
        """image_dir 之外的一个可读文件，作为穿越/注入的受害目标。"""
        c, image_dir = client
        victim = image_dir.parent / "secret.txt"
        victim.write_text("TOP-SECRET-CONTENT", encoding="utf-8")
        return c, victim

    def test_normal_file_still_accessible(self, client):
        c, _ = client
        assert c.get("/api/images/00_test.jpeg").status_code == 200

    def test_percent_encoded_backslash_dotdot_404(self, secret):
        c, victim = secret
        resp = c.get("/api/images/..%5C" + victim.name)
        assert resp.status_code == 404
        assert "TOP-SECRET-CONTENT" not in resp.text

    def test_raw_backslash_dotdot_404(self, secret):
        c, victim = secret
        resp = c.get("/api/images/..\\" + victim.name)
        assert resp.status_code == 404

    def test_encoded_dots_backslash_dotdot_404(self, secret):
        c, victim = secret
        resp = c.get("/api/images/%2e%2e%5C" + victim.name)
        assert resp.status_code == 404

    def test_absolute_windows_path_injection_404(self, secret):
        c, victim = secret
        encoded = quote(str(victim), safe=":")  # C:\... → C:%5C...，模拟盘符绝对路径注入
        resp = c.get("/api/images/" + encoded)
        assert resp.status_code == 404
        assert "TOP-SECRET-CONTENT" not in resp.text
