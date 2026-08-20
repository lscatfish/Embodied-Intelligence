"""预览拍照 endpoint 与 VisionService.capture_preview 测试（issue #107）。

纯预览拍照：不触发标定流程，固定文件名覆盖写，删除 VM 原文件防堆积。
"""

from __future__ import annotations

import asyncio
import shutil
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.vision.service import VisionService


def _make_config(image_dir) -> AppConfig:
    return AppConfig(
        _env_file=None,
        log_dir=str(image_dir / "logs"),
        image_dir=str(image_dir),
        waypoint_file=str(image_dir / "waypoints.json"),
    )


class TestCapturePreview:
    """VisionService.capture_preview：固定名覆写 + 删除 VM 原文件。"""

    @pytest.mark.asyncio
    async def test_copy_to_fixed_name_and_delete_source(self, tmp_path):
        vm = MagicMock()
        src = tmp_path / "00_20260731120000000.jpeg"
        src.write_bytes(b"\xff\xd8\xff-img")
        vm.capture_task_card = AsyncMock(return_value=str(src))
        vision = VisionService(vm, MagicMock())

        result = await vision.capture_preview(str(tmp_path))

        dst = tmp_path / "_preview.jpeg"
        assert result == str(dst)
        assert dst.read_bytes() == b"\xff\xd8\xff-img"
        assert not src.exists()  # VM 原文件已删除，目录不堆积

    @pytest.mark.asyncio
    async def test_overwrites_previous_preview(self, tmp_path):
        vm = MagicMock()
        src = tmp_path / "00_20260731120000001.jpeg"
        src.write_bytes(b"\xff\xd8\xff-img-v2")
        vm.capture_task_card = AsyncMock(return_value=str(src))
        vision = VisionService(vm, MagicMock())
        (tmp_path / "_preview.jpeg").write_bytes(b"\xff\xd8\xff-img-v1")

        await vision.capture_preview(str(tmp_path))

        assert (tmp_path / "_preview.jpeg").read_bytes() == b"\xff\xd8\xff-img-v2"

    @pytest.mark.asyncio
    async def test_copy_does_not_expose_partial_preview(self, tmp_path, monkeypatch):
        """新图复制期间，公开路径只能读取到完整旧图。"""
        vm = MagicMock()
        src = tmp_path / "00_20260731120000003.jpeg"
        new_image = b"\xff\xd8\xff-new-image\xff\xd9"
        src.write_bytes(new_image)
        vm.capture_task_card = AsyncMock(return_value=str(src))
        vision = VisionService(vm, MagicMock())
        preview = tmp_path / "_preview.jpeg"
        old_image = b"\xff\xd8\xff-old-image\xff\xd9"
        preview.write_bytes(old_image)
        copy_started = threading.Event()
        finish_copy = threading.Event()

        def slow_copyfile(source, destination):
            data = source.read_bytes()
            with open(destination, "wb") as stream:
                stream.write(data[:4])
                stream.flush()
                copy_started.set()
                assert finish_copy.wait(timeout=2)
                stream.write(data[4:])
            return destination

        monkeypatch.setattr(shutil, "copyfile", slow_copyfile)
        task = asyncio.create_task(vision.capture_preview(str(tmp_path)))
        try:
            assert await asyncio.to_thread(copy_started.wait, 2)
            assert preview.read_bytes() == old_image
        finally:
            finish_copy.set()
            await task

        assert preview.read_bytes() == new_image

    @pytest.mark.asyncio
    async def test_jpg_source_keeps_jpg_suffix_and_cleans_stale_variant(self, tmp_path):
        """VM 也可能产 .jpg：固定名跟随原扩展名，并清掉旧的另一变体。"""
        vm = MagicMock()
        src = tmp_path / "00_20260731120000002.jpg"
        src.write_bytes(b"\xff\xd8\xff-jpg")
        vm.capture_task_card = AsyncMock(return_value=str(src))
        vision = VisionService(vm, MagicMock())
        (tmp_path / "_preview.jpeg").write_bytes(b"\xff\xd8\xff-stale")

        result = await vision.capture_preview(str(tmp_path))

        assert result == str(tmp_path / "_preview.jpg")
        assert (tmp_path / "_preview.jpg").read_bytes() == b"\xff\xd8\xff-jpg"
        assert not (tmp_path / "_preview.jpeg").exists()  # 旧变体已清理
        assert not src.exists()

    @pytest.mark.asyncio
    async def test_empty_capture_returns_empty(self, tmp_path):
        vm = MagicMock()
        vm.capture_task_card = AsyncMock(return_value="")
        vision = VisionService(vm, MagicMock())

        assert await vision.capture_preview(str(tmp_path)) == ""
        assert not (tmp_path / "_preview.jpeg").exists()


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    # create_router 往模块级 router 上注册处理器：只能调一次（调多次会残留
    # 旧 config 闭包，先注册的处理器遮蔽后注册的）
    image_dir = tmp_path_factory.mktemp("images")
    config = _make_config(image_dir)
    gui = MagicMock()
    app = FastAPI()
    app.include_router(
        create_router(
            gui,
            config,
            camera_model_store=CameraModelStore(tmp_path_factory.mktemp("camera_model") / "camera_model.json"),
        )
    )
    return TestClient(app), gui, image_dir


class TestCameraSnapshotRoute:
    def test_agent_not_started_returns_503(self, client):
        c, gui, _ = client
        gui.get_context.return_value = None
        resp = c.post("/api/camera/snapshot")
        assert resp.status_code == 503

    def test_success_returns_fixed_filename(self, client):
        c, gui, _ = client
        ctx = MagicMock()
        ctx.vision.capture_preview = AsyncMock(return_value="/data/images/_preview.jpeg")
        gui.get_context.return_value = ctx
        resp = c.post("/api/camera/snapshot")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "image_filename": "_preview.jpeg"}

    def test_capture_failure_returns_502(self, client):
        c, gui, _ = client
        ctx = MagicMock()
        ctx.vision.capture_preview = AsyncMock(side_effect=RuntimeError("vm down"))
        gui.get_context.return_value = ctx
        assert c.post("/api/camera/snapshot").status_code == 502

        ctx.vision.capture_preview = AsyncMock(return_value="")
        assert c.post("/api/camera/snapshot").status_code == 502

    def test_image_list_excludes_underscore_prefixed(self, client):
        c, _, image_dir = client
        (image_dir / "00_20260731120000000.jpeg").write_bytes(b"\xff\xd8\xff-biz")
        (image_dir / "00_20260731115900000.jpg").write_bytes(b"\xff\xd8\xff-biz-jpg")
        (image_dir / "_preview.jpeg").write_bytes(b"\xff\xd8\xff-preview")
        (image_dir / "_preview.jpg").write_bytes(b"\xff\xd8\xff-preview-jpg")
        names = c.get("/api/images").json()
        # jpeg/jpg 业务图都收（按文件名倒序），"_" 前缀预览图两种扩展名都排除
        assert names == ["00_20260731120000000.jpeg", "00_20260731115900000.jpg"]
