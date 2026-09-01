# SPDX-License-Identifier: Apache-2.0
"""VmClient ↔ vm_smoke_server 集成测试（协议 V2.0 全链路，无需真机）。

覆盖：裸颜色检测（多点/零结果）、中文颜色、CAPTURE 拍照取新图、FAILED 报错。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.vision.vm.client import VmClient
from embodied_agent.vision.vm.protocol import VmProtocolError

_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[4] / "tools" / "vm_smoke_server" / "main.py"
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
    handle = _start_server("block", image_dir=str(tmp_path))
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
        # VM 原始角度 -9.174（图像顺时针正），协议层取反为世界系逆时针正
        assert result.objects[0].angle == pytest.approx(9.174)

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

    @pytest.mark.asyncio
    async def test_capture_timeout_no_new_image_returns_empty(self, tmp_path):
        """回执成功但不落盘：等新图超时 → 返回空字符串（不回退返回目录旧图，#1026）。

        协议 §8.2 只约定 CAPTURE 回执含 SUCCESS/FAILED 且总控弱解析，回执成功
        ≠ 文件已落盘；超时未等到新图返回 ""，与上层"未等到新图 = 失败"契约
        （任务对象播报失败 / CaptureError / REST 502）天然对接。
        """
        handle = _start_server("block", image_dir=str(tmp_path), capture_no_save=True)
        client = VmClient("127.0.0.1", handle.address[1], timeout=2.0, image_dir=str(tmp_path))
        assert await client.connect()
        # 目录已有旧图：超时不得回退返回该旧图（非空字符串会绕过失败感知链）
        (tmp_path / "00_202001010000000000.jpeg").write_bytes(b"stale")
        path = await client.capture_task_card(wait_timeout=0.2)
        assert path == ""
        await client.disconnect()
        handle.stop()


class TestProbe:
    @pytest.mark.asyncio
    async def test_probe_alive_service(self, vm_pair):
        """服务在线：PING 探活（协议 4.3 非法命令 ERROR 回执）→ True。"""
        client, _ = vm_pair
        assert await client.probe() is True

    @pytest.mark.asyncio
    async def test_probe_reuses_business_connection(self, tmp_path):
        """探活复用业务连接（不开独立连接）：已连接时探活不新增连接。

        单客户端服务端（VM）下独立连接拿不到响应会假离线，故探活必须复用业务连接。
        """
        handle = _start_server("block", image_dir=str(tmp_path))
        client = VmClient("127.0.0.1", handle.address[1], timeout=2.0, image_dir=str(tmp_path))
        assert await client.connect()
        assert await client.probe() is True
        assert client.is_connected is True  # 探活未断开/未新建连接
        await client.disconnect()
        handle.stop()

    @pytest.mark.asyncio
    async def test_probe_unreachable(self, tmp_path):
        """连不上：锁内惰性重连失败 → False（不抛异常）。

        探活封顶（#1119）由基类 tests/embodied_agent/net/test_tcp_line_client.py 锁定，
        本用例只验证拒连场景的 False 语义。
        """
        client = VmClient("127.0.0.1", 1, timeout=0.5, image_dir=str(tmp_path))
        assert await client.probe() is False
        assert client.is_connected is False

    @pytest.mark.asyncio
    async def test_probe_detects_dead_peer(self, tmp_path):
        """半开连接揭穿：对端死后本地 socket 还在（is_connected 假 True）。

        新语义：probe 复用业务连接发 PING，对端已死 → send_command 收发失败自行断开
        业务连接，is_connected 反映真实离线状态（探活与工作同一接缝，矛盾从构造上消失）。
        """
        holder: dict = {"tasks": []}

        async def _on_conn(reader, writer):
            holder["tasks"].append(asyncio.current_task())
            holder["writer"] = writer
            try:
                await reader.read(1024)
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass

        server = await asyncio.start_server(_on_conn, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = VmClient("127.0.0.1", port, timeout=0.5, image_dir=str(tmp_path))
        assert await client.connect()

        holder["writer"].close()  # 对端异常死亡（客户端不知情）
        # 探活复用业务连接：PING 收发失败 → False，且 send_command 断开假连接
        assert await client.probe() is False
        assert client.is_connected is False

        # 收尾不 wait_closed：Windows Proactor 上服务端 transport 的 EOF 关闭
        # 不可靠，等它会挂死；listening socket 关闭即可，残留由事件循环回收
        await client.disconnect()
        for t in holder["tasks"]:
            t.cancel()
        server.close()
