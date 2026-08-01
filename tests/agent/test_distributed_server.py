"""分布式服务端测试。

用 asyncio TCP 客户端模拟 AI 盒子，测试 DistributedServer 的核心功能：
- 接受连接
- 接收 voice_command / wakeup_detected / heartbeat
- speak_text 发送给盒子
- 盒子回传 tts_finished 解开 wait_for_tts_done
- 盒子断线后重置状态
"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.distributed.protocol import (
    create_heartbeat,
    create_tts_finished,
    create_voice_command,
    create_wakeup_detected,
    decode_message,
    encode_message,
)


def _get_unused_port():
    """获取一个可用端口。"""
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _make_server(port=None):
    """创建并启动一个 DistributedServer。"""
    from embodied_agent.distributed.server import DistributedServer

    if port is None:
        port = _get_unused_port()
    srv = DistributedServer(host="127.0.0.1", port=port, assets_dir="./assets/speech")
    started = await srv.start()
    assert started
    return srv


async def _make_box(port):
    """模拟盒子 TCP 客户端连接。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await asyncio.sleep(0.1)  # 等待服务端处理连接
    return reader, writer


class TestDistributedServerConnection:
    """连接管理测试。"""

    @pytest.mark.asyncio
    async def test_box_connect_sets_connected(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            assert srv.is_connected is True
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_box_disconnect_clears_connected(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            assert srv.is_connected is True
            writer.close()
            await writer.wait_closed()
            for _ in range(50):
                if not srv.is_connected:
                    break
                await asyncio.sleep(0.1)
            assert srv.is_connected is False
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_reject_second_box(self):
        srv = await _make_server()
        try:
            reader1, writer1 = await _make_box(srv._port)
            reader2, writer2 = await asyncio.open_connection("127.0.0.1", srv._port)
            await asyncio.sleep(0.1)
            data = await reader2.read(100)
            assert data == b""
            writer2.close()
            try:
                await writer2.wait_closed()
            except Exception:
                pass
            assert srv.is_connected is True
            writer1.close()
            await writer1.wait_closed()
        finally:
            await srv.stop()


class TestDistributedServerMessages:
    """消息收发测试。"""

    @pytest.mark.asyncio
    async def test_receive_voice_command_triggers_asr_callback(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            received = []
            srv.on_asr_result(lambda text: received.append(text))

            msg = create_voice_command("执行任务一")
            writer.write(encode_message(msg))
            await writer.drain()
            await asyncio.sleep(0.2)
            assert received == ["执行任务一"]
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_receive_wakeup_triggers_callback(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            triggered = []
            srv.on_wakeup(lambda: triggered.append(True))

            msg = create_wakeup_detected("小具同学")
            writer.write(encode_message(msg))
            await writer.drain()
            await asyncio.sleep(0.2)
            assert triggered == [True]
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_receive_heartbeat_updates_timestamp(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            old_ts = srv._last_heartbeat
            await asyncio.sleep(0.05)

            msg = create_heartbeat()
            writer.write(encode_message(msg))
            await writer.drain()
            await asyncio.sleep(0.1)
            assert srv._last_heartbeat > old_ts
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_speak_text_sends_to_box(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            await srv.speak("你好世界")
            line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            msg = decode_message(line)
            assert msg.msg_type.value == "speak_text"
            assert msg.data["text"] == "你好世界"
            assert "request_id" in msg.data
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_tts_finished_unblocks_wait(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            await srv.speak("测试")
            line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            speak_msg = decode_message(line)
            req_id = speak_msg.data["request_id"]

            finished = create_tts_finished(req_id)
            writer.write(encode_message(finished))
            await writer.drain()

            # 等待 tts_finished 被处理
            await asyncio.sleep(0.2)
            assert srv._tts_event.is_set()
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_speak_when_box_disconnected_sets_event(self):
        srv = await _make_server()
        try:
            assert srv.is_connected is False
            await srv.speak("测试")
            assert srv._tts_event.is_set()
        finally:
            await srv.stop()


class TestDistributedServerProbe:
    """探活测试。"""

    @pytest.mark.asyncio
    async def test_probe_connected(self):
        srv = await _make_server()
        try:
            reader, writer = await _make_box(srv._port)
            ok, msg = await srv.probe()
            assert ok is True
            assert "已连接" in msg
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    @pytest.mark.asyncio
    async def test_probe_disconnected(self):
        srv = await _make_server()
        try:
            ok, msg = await srv.probe()
            assert ok is False
            assert "未连接" in msg
        finally:
            await srv.stop()
