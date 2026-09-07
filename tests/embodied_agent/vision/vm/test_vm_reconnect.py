# SPDX-License-Identifier: Apache-2.0
"""VmClient 断线重连测试（使用现有 vm_smoke_server 基础设施）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# tests/vision 目录入 sys.path（color_testkit 符号，跨目录先例同 camera_model_testkit）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.vision.vm.client import VmClient  # noqa: E402

# 冒烟服务端装配经同目录 smoke_testkit 单点（#1836 收敛，sys.modules 单次注入）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_testkit import start_smoke_server  # noqa: E402


@pytest.mark.asyncio
async def test_vm_reconnects_after_connection_lost(tmp_path):
    """冒烟服务重启后，VmClient.send_command 应自动重连。"""
    handle = start_smoke_server("block", image_dir=str(tmp_path))
    port = handle.port
    vm = VmClient("127.0.0.1", port, timeout=2.0, image_dir=str(tmp_path))

    # 首次通信
    await vm.connect()
    result = await vm.detect_objects(EN_RED)
    assert result is not None

    # 模拟断连：关闭服务端 → 客户端 writer 失效
    handle.stop()
    await vm.disconnect()
    assert not vm.is_connected

    # 重启服务（同端口）
    server2 = start_smoke_server("block", port=port, image_dir=str(tmp_path))

    # 关键断言：send_command 自动重连
    result2 = await vm.detect_objects(EN_RED)
    assert result2 is not None
    assert vm.is_connected

    server2.stop()


@pytest.mark.asyncio
async def test_vm_no_server_raises_connection_error():
    """无服务时 send_command 抛 ConnectionError（不挂起）。"""
    vm = VmClient("127.0.0.1", 19999, timeout=0.5)
    with pytest.raises(ConnectionError):
        await vm.send_command(EN_RED)
