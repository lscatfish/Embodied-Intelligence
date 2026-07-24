"""集成测试：用 mock 服务验证异步 VmClient / RobotClient 的真实 TCP 通信。"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.robot.client import RobotClient
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.vm_client import VmClient

# 复用 tools/mock 里的响应构建逻辑
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from mock.vm_server import MOCK_DETECTIONS, build_response  # noqa: E402

# ─── Mock VM TCP 服务端（线程内） ───


class MockVmServer:
    """线程内 VM TCP 服务端，按 build_response 响应。"""

    def __init__(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass

    def _run(self):
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except (socket.timeout, OSError):
                continue
            with conn:
                conn.settimeout(0.2)
                buf = b""
                while not self._stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    while b"\r\n" in buf:
                        line, buf = buf.split(b"\r\n", 1)
                        cmd = line.decode("ascii", errors="replace").strip()
                        if cmd:
                            conn.sendall(build_response(cmd).encode("ascii"))


@pytest.fixture
def vm_server():
    server = MockVmServer()
    server.start()
    yield server
    server.stop()


# ─── VmClient 集成测试 ───


class TestVmClientIntegration:
    @pytest.mark.asyncio
    async def test_detect_single_block(self, vm_server):
        client = VmClient(host="127.0.0.1", port=vm_server.port, timeout=2.0)
        assert await client.connect()
        try:
            result = await client.detect_block("red")
            assert len(result.objects) == 1
            assert isinstance(result.objects[0], BlockObject)
            assert result.objects[0].color == "red"
            assert result.objects[0].x == pytest.approx(40.2, abs=0.01)
            assert result.objects[0].y == pytest.approx(-15.3, abs=0.01)
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_detect_chinese_color(self, vm_server):
        """中文颜色应映射为英文 VM 命令（红 → B_RED）。"""
        client = VmClient(host="127.0.0.1", port=vm_server.port, timeout=2.0)
        assert await client.connect()
        try:
            result = await client.detect_block("红")
            assert len(result.objects) == 1
            assert result.command == "B_RED"
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_detect_multi_tray(self, vm_server):
        """T_RED 返回 2 个物体（多行响应完整读取，模拟同色冲突）。"""
        client = VmClient(host="127.0.0.1", port=vm_server.port, timeout=2.0)
        assert await client.connect()
        try:
            result = await client.detect_tray("red")
            assert len(result.objects) == 2
            assert all(isinstance(t, TrayObject) for t in result.objects)
            assert all(t.color == "red" for t in result.objects)
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_detect_all_six_colors(self, vm_server):
        client = VmClient(host="127.0.0.1", port=vm_server.port, timeout=2.0)
        assert await client.connect()
        try:
            for color in ["red", "orange", "yellow", "green", "blue", "purple"]:
                expected = len(MOCK_DETECTIONS[f"B_{color.upper()}"])
                result = await client.detect_block(color)
                assert len(result.objects) == expected, f"{color} 检测数量不符"
        finally:
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_connect_failure(self):
        """连接不存在的端口应返回 False。"""
        client = VmClient(host="127.0.0.1", port=1, timeout=0.5)
        assert not await client.connect()
        assert not client.is_connected


# ─── Mock AUBO 设备（线程内，作为 TCP 客户端连 RobotClient） ───


class MockAuboDevice:
    """模拟 AUBO：连接 RobotClient 服务端，对命令回 OK/POSE。"""

    POSE = "POSE,0.300000,-0.200000,0.150000,1.000000,0.000000,0.000000,0.000000"

    def __init__(self, port):
        self._port = port
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._sock: socket.socket | None = None
        self.received: list[str] = []

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def _run(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.connect(("127.0.0.1", self._port))
        except OSError:
            return
        self._sock = sock
        sock.settimeout(0.2)
        buf = ""
        while not self._stop.is_set():
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk.decode("ascii", errors="replace")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                cmd = line.rstrip("\r")
                if not cmd:
                    continue
                self.received.append(cmd)
                if cmd.startswith("GETPOSE"):
                    sock.sendall((self.POSE + "\n").encode("ascii"))
                else:
                    sock.sendall(b"OK\n")
        sock.close()


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest_asyncio.fixture
async def robot_pair():
    """启动 RobotClient 服务端 + Mock AUBO 客户端，返回 (client, device)。"""
    port = _free_port()
    client = RobotClient(host="127.0.0.1", port=port, timeout=2.0)
    await client.establish()  # server 模式：启动 accept 循环
    device = MockAuboDevice(port)
    device.start()
    # 等待 Lua（mock）连入
    for _ in range(200):
        if client.is_connected:
            break
        await asyncio.sleep(0.01)
    assert client.is_connected, "RobotClient 未能接受连接"
    yield client, device
    device.stop()
    await client.disconnect()


# ─── RobotClient 集成测试 ───


class TestRobotClientIntegration:
    @pytest.mark.asyncio
    async def test_move_joint(self, robot_pair):
        client, device = robot_pair
        assert await client.move_joint(0.3, -0.2, 0.15, 1, 0, 0, 0)
        assert any(c.startswith("MOVEJ") for c in device.received)

    @pytest.mark.asyncio
    async def test_move_line_and_io(self, robot_pair):
        client, device = robot_pair
        assert await client.move_line(0.3, -0.2, 0.1, 1, 0, 0, 0)
        assert await client.grip()
        assert await client.release()
        assert await client.light_on()
        assert await client.light_off()
        cmds = device.received
        assert any(c.startswith("MOVEL") for c in cmds)
        assert "GRIP" in cmds
        assert "RELEASE" in cmds
        assert "LIGHT_ON" in cmds
        assert "LIGHT_OFF" in cmds

    @pytest.mark.asyncio
    async def test_relative_moves(self, robot_pair):
        client, device = robot_pair
        assert await client.descend(0.05)
        assert await client.ascend(0.05)
        assert await client.move_rel(0.01, 0.0, 0.0)
        assert await client.rotate_rel(0.0, 0.0, 0.1)
        cmds = device.received
        assert any(c.startswith("DESCEND") for c in cmds)
        assert any(c.startswith("ASCEND") for c in cmds)
        assert any(c.startswith("MOVE_REL") for c in cmds)
        assert any(c.startswith("ROTATE_REL") for c in cmds)

    @pytest.mark.asyncio
    async def test_get_pose(self, robot_pair):
        client, device = robot_pair
        pose = await client.get_pose()
        assert pose.x == pytest.approx(0.3)
        assert pose.y == pytest.approx(-0.2)
        assert pose.z == pytest.approx(0.15)
        assert pose.qw == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_home_speed_stop(self, robot_pair):
        client, device = robot_pair
        assert await client.go_home()
        assert await client.set_speed(0.05)
        assert await client.stop()
        cmds = device.received
        assert "HOME" in cmds
        assert any(c.startswith("SPEED") for c in cmds)
        assert "STOP" in cmds

    @pytest.mark.asyncio
    async def test_reconnect_after_disconnect(self, robot_pair):
        """Lua 断开后，accept 循环应能等待并接受到新连接（server 模式重连）。"""
        client, device = robot_pair
        device.stop()
        # 等 RobotClient 侧感知断开（通过一次失败的命令）
        try:
            await asyncio.wait_for(client._send_command("GETPOSE"), timeout=2.0)
        except ConnectionError:
            pass
        assert not client.is_connected
        # 新设备连入，无需重启
        device2 = MockAuboDevice(client._port)
        device2.start()
        try:
            for _ in range(200):
                if client.is_connected:
                    break
                await asyncio.sleep(0.01)
            assert client.is_connected, "断线后未能接受新连接"
            assert await client.go_home()
        finally:
            device2.stop()


# ─── Mock 机械臂 TCP 服务端（供 RobotClient 客户端模式连接） ───


class MockRobotServer:
    """模拟作为 TCP 服务端的机械臂：接收 LF 命令，回 OK/POSE。"""

    POSE = "POSE,0.300000,-0.200000,0.150000,1.000000,0.000000,0.000000,0.000000"

    def __init__(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self.received: list[str] = []
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass

    def _run(self):
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except (socket.timeout, OSError):
                continue
            with conn:
                conn.settimeout(0.2)
                buf = ""
                while not self._stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk.decode("ascii", errors="replace")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        cmd = line.rstrip("\r")
                        if not cmd:
                            continue
                        self.received.append(cmd)
                        if cmd.startswith("GETPOSE"):
                            conn.sendall((self.POSE + "\n").encode("ascii"))
                        else:
                            conn.sendall(b"OK\n")


@pytest_asyncio.fixture
async def robot_client_mode():
    """RobotClient 客户端模式连接到 MockRobotServer。"""
    server = MockRobotServer()
    client = RobotClient(host="127.0.0.1", port=server.port, timeout=2.0, mode="client")
    await client.establish()
    assert client.is_connected, "客户端模式连接失败"
    yield client, server
    await client.disconnect()
    server.stop()


class TestRobotClientClientMode:
    def test_mode_validation(self):
        with pytest.raises(ValueError):
            RobotClient(mode="invalid")

    @pytest.mark.asyncio
    async def test_client_mode_commands(self, robot_client_mode):
        client, server = robot_client_mode
        assert await client.move_joint(0.3, -0.2, 0.15, 1, 0, 0, 0)
        assert await client.grip()
        assert await client.release()
        cmds = server.received
        assert any(c.startswith("MOVEJ") for c in cmds)
        assert "GRIP" in cmds
        assert "RELEASE" in cmds

    @pytest.mark.asyncio
    async def test_client_mode_get_pose(self, robot_client_mode):
        client, server = robot_client_mode
        pose = await client.get_pose()
        assert pose.x == pytest.approx(0.3)
        assert pose.y == pytest.approx(-0.2)
        assert pose.qw == pytest.approx(1.0)


class TestCancelMidCommand:
    """命令在飞时取消（review P0#1）：锁必须持有到事务结束，后续 STOP 不并发 readline。"""

    @pytest.mark.asyncio
    async def test_cancel_then_stop_no_protocol_corruption(self):
        # 慢响应设备：命令 1s 后才回 OK
        port = _free_port()
        client = RobotClient(host="127.0.0.1", port=port, timeout=5.0)
        await client.establish()

        class SlowAubo(MockAuboDevice):
            def _run(self):
                import time as _time

                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.connect(("127.0.0.1", self._port))
                except OSError:
                    return
                self._sock = sock
                sock.settimeout(0.2)
                buf = ""
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk.decode("ascii", errors="replace")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        cmd = line.rstrip("\r")
                        if not cmd:
                            continue
                        self.received.append(cmd)
                        _time.sleep(1.0)  # 慢 OK
                        sock.sendall(b"OK\n")
                sock.close()

        device = SlowAubo(port)
        device.start()
        try:
            for _ in range(200):
                if client.is_connected:
                    break
                await asyncio.sleep(0.01)
            assert client.is_connected

            # 发一个慢命令并在 0.2s 后取消（命令在飞）
            move_task = asyncio.create_task(client.move_joint(0.3, -0.2, 0.15, 1, 0, 0, 0))
            await asyncio.sleep(0.2)
            move_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await move_task
            # shield：取消后锁持有到 OK 读完（1s 慢响应），连接保持
            assert client.is_connected

            # 紧接着 STOP 必须干净成功（无并发 readline / 无 RuntimeError）
            assert await asyncio.wait_for(client.stop(), timeout=5.0)
            assert "STOP" in device.received
            # 再发一条命令仍正常（流未错位）
            assert await asyncio.wait_for(client.go_home(), timeout=5.0)
        finally:
            device.stop()
            await client.disconnect()
