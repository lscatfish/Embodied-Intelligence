"""VmClient 断线重连测试（使用现有 vm_smoke_server 基础设施）。"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.vision.vm_client import VmClient

_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[2] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)


def _start_server(region="block", **kwargs):
    server = smoke.VmSmokeServer(("127.0.0.1", 0), smoke.Scene({}), region, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.server_address[1]


@pytest.mark.asyncio
async def test_vm_reconnects_after_connection_lost(tmp_path):
    """冒烟服务重启后，VmClient.send_raw 应自动重连。"""
    server, thread, port = _start_server("block", image_dir=str(tmp_path), image_pool=str(tmp_path / "nopool"))
    vm = VmClient("127.0.0.1", port, timeout=2.0, image_dir=str(tmp_path))

    # 首次通信
    await vm.connect()
    result = await vm.detect_objects("RED")
    assert result is not None

    # 模拟断连：关闭服务端 → 客户端 writer 失效
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)
    await vm._close()
    assert not vm.is_connected

    # 重启服务（同端口）
    server2 = smoke.VmSmokeServer(
        ("127.0.0.1", port), smoke.Scene({}), "block", image_dir=str(tmp_path), image_pool=str(tmp_path / "nopool")
    )
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()

    # 关键断言：send_raw 自动重连
    result2 = await vm.detect_objects("RED")
    assert result2 is not None
    assert vm.is_connected

    server2.shutdown()
    server2.server_close()
    thread2.join(timeout=2)


@pytest.mark.asyncio
async def test_vm_no_server_raises_connection_error():
    """无服务时 send_raw 抛 ConnectionError（不挂起）。"""
    vm = VmClient("127.0.0.1", 19999, timeout=0.5)
    with pytest.raises(ConnectionError):
        await vm.send_raw("RED")
