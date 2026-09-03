# SPDX-License-Identifier: Apache-2.0
"""VmClient 断线重连测试（使用现有 vm_smoke_server 基础设施，采图链路）。"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

import pytest

from embodied_agent.vision.vm.client import VmClient

_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[4] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)


def _start_server(**kwargs):
    server = smoke.VmSmokeServer(("127.0.0.1", 0), **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.server_address[1]


@pytest.mark.asyncio
async def test_vm_reconnects_after_connection_lost(tmp_path):
    """冒烟服务重启后，VmClient.send_command 应自动重连（经 CAPTURE 验证）。"""
    server, thread, port = _start_server(image_dir=str(tmp_path))
    vm = VmClient("127.0.0.1", port, timeout=2.0, image_dir=str(tmp_path))

    # 首次通信：CAPTURE 拿到新图
    await vm.connect()
    first = await vm.capture_task_card()
    assert first != ""

    # 模拟断连：关闭服务端 → 客户端 writer 失效
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)
    await vm.disconnect()
    assert not vm.is_connected

    # 重启服务（同端口）
    server2 = smoke.VmSmokeServer(("127.0.0.1", port), image_dir=str(tmp_path))
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()

    # 关键断言：send_command 自动重连（重连后的 CAPTURE 仍拿到新图）
    second = await vm.capture_task_card()
    assert second != ""
    assert vm.is_connected

    server2.shutdown()
    server2.server_close()
    thread2.join(timeout=2)


@pytest.mark.asyncio
async def test_vm_no_server_raises_connection_error():
    """无服务时 send_command 抛 ConnectionError（不挂起）。"""
    vm = VmClient("127.0.0.1", 19999, timeout=0.5)
    with pytest.raises(ConnectionError):
        await vm.send_command("CAPTURE")
