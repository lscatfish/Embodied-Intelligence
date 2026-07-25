"""VmClient ↔ vm_smoke_server 集成测试（协议 V2.0 全链路，无需真机）。

覆盖：裸颜色检测（多点/零结果）、中文颜色、CAPTURE 拍照取新图、FAILED 报错。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.vision.protocol import VmProtocolError
from embodied_agent.vision.vm_client import VmClient

_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[2] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke  # dataclass 处理需要在 sys.modules 中可查找
_spec.loader.exec_module(smoke)


class _ServerHandle:
    def __init__(self, server, thread):
        self.server = server
        self.thread = thread
        self.address = server.server_address

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _start_server(region="block", **kwargs):
    server = smoke.VmSmokeServer(("127.0.0.1", 0), smoke.Scene({}), region, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return _ServerHandle(server, thread)


@pytest_asyncio.fixture()
async def vm_pair(tmp_path):
    handle = _start_server("block", image_dir=str(tmp_path), image_pool=str(tmp_path / "nopool"))
    client = VmClient("127.0.0.1", handle.address[1], timeout=2.0, image_dir=str(tmp_path))
    assert await client.connect()
    yield client, tmp_path
    await client.disconnect()
    handle.stop()


class TestDetect:
    @pytest.mark.asyncio
    async def test_detect_single_object(self, vm_pair):
        client, _ = vm_pair
        result = await client.detect_objects("RED")
        assert len(result.objects) == 1
        assert result.objects[0].x == pytest.approx(-47.437)
        assert result.objects[0].angle == pytest.approx(-9.174)

    @pytest.mark.asyncio
    async def test_detect_chinese_color(self, vm_pair):
        """中文颜色经 colors.to_en 转换后查询。"""
        client, _ = vm_pair
        result = await client.detect_objects("红")
        assert len(result.objects) == 1

    @pytest.mark.asyncio
    async def test_detect_not_found_is_not_error(self, vm_pair):
        """零结果与通信错误区分：not_found=True，不抛异常。"""
        handle = _start_server("block")
        # 移走 RED 方块后查询应得零结果
        handle.server.scene = smoke.Scene({"RED": "YELLOW"})
        client = VmClient("127.0.0.1", handle.address[1], timeout=2.0)
        assert await client.connect()
        result = await client.detect_objects("RED")
        assert result.not_found
        assert result.objects == []
        await client.disconnect()
        handle.stop()


class TestCapture:
    @pytest.mark.asyncio
    async def test_capture_returns_new_image(self, vm_pair):
        """CAPTURE 成功 → 返回本次拍照新生成的 00_*.jpeg（不读悬空旧图）。"""
        client, tmp_path = vm_pair
        stale = tmp_path / "00_202001010000000000.jpeg"
        stale.write_bytes(b"stale")
        path = await client.capture_task_card()
        assert Path(path).name.startswith("00_")
        assert Path(path).name != stale.name
        assert Path(path).parent == tmp_path

    @pytest.mark.asyncio
    async def test_capture_failed_raises(self, tmp_path):
        handle = _start_server("block", image_dir=str(tmp_path), capture_fail=True)
        client = VmClient("127.0.0.1", handle.address[1], timeout=2.0, image_dir=str(tmp_path))
        assert await client.connect()
        with pytest.raises(VmProtocolError):
            await client.capture_task_card()
        await client.disconnect()
        handle.stop()
