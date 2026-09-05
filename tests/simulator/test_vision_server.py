# SPDX-License-Identifier: Apache-2.0
"""仿真视觉 TCP 服务端测试（issue #406）：协议层回归。

全部用**真实 VmClient**（src/embodied_agent/vision/vm/client.py，不改一行）直连
127.0.0.1 临时端口跑通：PING 探活 → CAPTURE 出图落盘（真机 00_*.jpeg 命名）→
滚动保留上限 → 非法命令/故障注入。

渲染器注入 `FakeJpegRenderer`（tests/simulator/render_testkit.py，只伪造浏览器
I/O）——本文件只锁 TCP 协议与落盘链路，CI 无浏览器环境可跑；渲染内容语义（尺寸/
六色色域/按位姿出图/检测全链路）由真实 `WebGLRenderer` 测试锁定
（tests/simulator/render/webgl/，skipif 无浏览器/GPU 环境，见 tests/AGENTS.md）。

图片 fixture 全部由渲染器/cv2 现场生成，不依赖 data/ 目录。单测试 <5s。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import cv2
import numpy as np
import pytest
import pytest_asyncio
from render_testkit import make_capture_service

from embodied_agent.vision.vm.client import VmClient
from embodied_agent.vision.vm.protocol import VmProtocolError
from simulator.net.vision_server import create_vision_server
from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.world.layout import default_world


@pytest_asyncio.fixture
async def rig(tmp_path):
    """默认布局世界 + 假渲染器 + 仿真视觉服务 + 已连接的真实 VmClient（共享 image_dir）。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(make_capture_service(world), image_dir, "127.0.0.1", 0) as server:
        # timeout 5s：程序表面纹理（paper/steel）进程级首算 ~2.9s 已被
        # make_capture_service 构造期预热移出 CAPTURE 窗口（#1177），首帧 CAPTURE
        # 只剩 3072×2048 假渲染出图 + JPEG 编码——xdist 并发争 CPU 时 5s 足够
        # （曾因冷成本落在窗口内被击穿，误归因于任务卡占位纹理后临时放宽到 15s）
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        yield world, server, client, image_dir
        await client.close()


async def _raw_command(port: int, line: str) -> str:
    """裸 socket 发一行命令（CRLF 结尾）读一行响应（覆盖 client 没有方法的非法输入）。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write((line + "\r\n").encode("ascii"))
        await writer.drain()
        return (await reader.readline()).decode("ascii").rstrip("\r\n")
    finally:
        writer.close()


# ---------- 探活与 CAPTURE ----------


@pytest.mark.asyncio
async def test_ping_probe_online(rig):
    """PING 探活：真机无 PING 命令，非空 ERROR 回执即在线（VmClient.probe 约定）。"""
    _, _, client, _ = rig
    assert await client.probe()
    assert client.is_connected


@pytest.mark.asyncio
async def test_capture_writes_real_named_image(rig):
    """CAPTURE 成功回执 + image_dir 出现真机命名 00_*.jpeg，可解码且尺寸为相机分辨率。

    尺寸语义（渲染器输出 3072×2048）由 WebGLRenderer 语义测试锁定；本测试用假渲染器
    同尺寸字节回归落盘链路（FakeJpegRenderer 默认 3072×2048）。
    """
    _, _, client, image_dir = rig
    path = await client.capture_task_card()
    assert path.startswith(str(image_dir))
    assert path.split("\\")[-1].split("/")[-1].startswith("00_") and path.endswith(".jpeg")
    image = cv2.imread(path)
    assert image is not None and image.shape == (2048, 3072, 3)


@pytest.mark.asyncio
async def test_capture_rolling_retention(tmp_path):
    """目录管理对齐真机：连续 CAPTURE 超出保存上限时删最旧，保留最新 max_images 张。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"

    def image_names() -> set[str]:
        return {p.name for p in image_dir.glob("00_*.jpeg")}

    async with create_vision_server(make_capture_service(world), image_dir, "127.0.0.1", 0, max_images=5) as server:
        # 回执即本轮写盘+目录维护完成（无并发 CAPTURE），回执后快照即终态：
        # 每轮集合差 = 本轮新写入的文件名——按写入时间序直接锁滚动方向（#1145）
        prev: set[str] = set()
        written: list[set[str]] = []
        for _ in range(8):
            assert await _raw_command(server.port, "CAPTURE") == "SUCCESS;0;CAPTURE;"
            current = image_names()
            written.append(current - prev)
            prev = current
    final = image_names()
    assert len(final) == 5  # 保存上限
    assert all(len(names) == 1 for names in written)  # 每次 CAPTURE 恰写一张，且活过本轮
    # 保留的恰是最后 5 次 CAPTURE 写入的那批（删最旧保最新；写反则留的是 written[:5] 必红）
    assert final == set().union(*written[-5:])


# ---------- 事件循环红线（#1099：存图磁盘 I/O 必须 to_thread 下放） ----------


def _off_loop_guard() -> None:
    """to_thread 工作线程无 running loop；在事件循环线程执行即失败（#1099 红线）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("存图磁盘 I/O 不得在事件循环线程执行")


@pytest.mark.asyncio
async def test_capture_offloads_disk_io_to_thread(monkeypatch, tmp_path) -> None:
    """CAPTURE 存图磁盘 I/O（mkdir/写盘/glob/unlink）在 to_thread 工作线程执行。

    #1099 红线（手法对齐 test_panel_layouts/#1105）：修复前 _write_image 同步跑在
    事件循环线程，image_dir 落在慢速介质时事件循环整体冻结。本测试把存图路径的四个
    磁盘操作（全为 `_write_image` 独用、客户端不碰）逐一包上 off-loop 守卫，走真实
    CAPTURE 回执验证：任一操作回到事件循环线程即红。客户端用裸 socket 收尾
    （_raw_command），避免 VmClient 轮询的 exists/stat 干扰守卫。
    """
    world = default_world(seed=42)
    capture = make_capture_service(world)  # 先构造出图服务，避免装载期 Path I/O 误触守卫
    image_dir = tmp_path / "images"
    real_write = Path.write_bytes
    real_mkdir = Path.mkdir
    real_glob = Path.glob
    real_unlink = Path.unlink

    def _guarded_write(self: Path, data: bytes) -> None:
        _off_loop_guard()
        real_write(self, data)

    def _guarded_mkdir(self: Path, *args, **kwargs) -> None:
        _off_loop_guard()
        real_mkdir(self, *args, **kwargs)

    def _guarded_glob(self: Path, pattern: str):
        _off_loop_guard()
        yield from real_glob(self, pattern)

    def _guarded_unlink(self: Path, *args, **kwargs) -> None:
        _off_loop_guard()
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_bytes", _guarded_write)
    monkeypatch.setattr(Path, "mkdir", _guarded_mkdir)
    monkeypatch.setattr(Path, "glob", _guarded_glob)
    monkeypatch.setattr(Path, "unlink", _guarded_unlink)

    # 连续 CAPTURE 触发滚动保留（删最旧），覆盖 unlink 路径也在工作线程执行
    async with create_vision_server(capture, image_dir, "127.0.0.1", 0, max_images=2) as server:
        for _ in range(3):
            assert await _raw_command(server.port, "CAPTURE") == "SUCCESS;0;CAPTURE;"
    # 终态断言用 iterdir（守卫下不再做 glob）：保留上限 2，先写的那张已被删
    names = sorted(p.name for p in image_dir.iterdir())
    assert len(names) == 2
    assert all(n.startswith("00_") and n.endswith(".jpeg") for n in names)


# ---------- 非法命令与故障注入 ----------


@pytest.mark.asyncio
async def test_unknown_command_error_format(rig):
    """非法命令一律 ERROR;0;<CMD>;——含 VM BRANCH 颜色协议命令（本服务不实现）。"""
    _, server, _, _ = rig
    assert await _raw_command(server.port, "FOO") == "ERROR;0;FOO;"
    assert await _raw_command(server.port, "RED") == "ERROR;0;RED;"
    assert await _raw_command(server.port, "PING") == "ERROR;0;PING;"
    assert await _raw_command(server.port, "") == "ERROR;0;EMPTY;"


@pytest.mark.asyncio
async def test_capture_fail_injection(tmp_path):
    """故障注入：capture_fail=True 时 CAPTURE 不写图、回 FAILED，VmClient 抛 VmProtocolError。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(
        make_capture_service(world), image_dir, "127.0.0.1", 0, capture_fail=True
    ) as server:
        assert await _raw_command(server.port, "CAPTURE") == "FAILED;0;CAPTURE;"
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        with pytest.raises(VmProtocolError, match="FAILED"):
            await client.capture_task_card()
        await client.close()
    assert not list(image_dir.glob("00_*.jpeg"))


@pytest.mark.asyncio
async def test_fail_next_capture_one_shot(tmp_path):
    """一次性采图失败注入（#1403）：arm 后下一次 CAPTURE 回 FAILED 并自动解除。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(make_capture_service(world), image_dir, "127.0.0.1", 0) as server:
        assert server.fail_next_capture_armed is False
        assert server.arm_fail_next_capture() is True
        assert server.fail_next_capture_armed is True
        # 命中：回 FAILED 且不写图
        assert await _raw_command(server.port, "CAPTURE") == "FAILED;0;CAPTURE;"
        assert server.fail_next_capture_armed is False
        # 自动解除后恢复 SUCCESS 并写图（图片 JSON 体可解码）
        assert await _raw_command(server.port, "CAPTURE") == "SUCCESS;0;CAPTURE;"
        assert server.fail_next_capture_armed is False
        assert list(image_dir.glob("00_*.jpeg"))
        # arm-消费之间的查询状态不因查询而解除（查询只读）
        assert server.arm_fail_next_capture() is True
        assert server.fail_next_capture_armed is True
        assert server.fail_next_capture_armed is True


class _ExplodingRenderer(SceneRenderer):
    """渲染后端故障替身（issue #1104）：render 恒抛错（伪造渲染 I/O 边界故障）。

    render_jpeg 走基类默认实现（render 后编码），render 抛错即原样上抛。
    """

    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        raise RuntimeError("渲染后端故障")


@pytest.mark.asyncio
async def test_capture_renderer_failure_returns_failed_keeps_connection(tmp_path):
    """CAPTURE 渲染后端故障（#1104）：回 FAILED 回执且连接保持，不写图。

    修复前渲染异常从 handler 逃逸 → 客户端只见 EOF 无回执，VmClient 误判为
    连接掉线进重连循环（坏渲染器继续服役，视觉服务表现成反复掉线）。
    """
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(
        make_capture_service(world, renderer=_ExplodingRenderer()), image_dir, "127.0.0.1", 0
    ) as server:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        try:
            writer.write(b"CAPTURE\r\n")
            await writer.drain()
            assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "FAILED;0;CAPTURE;"
            # 同一连接继续一问一答，不再裸断
            writer.write(b"PING\r\n")
            await writer.drain()
            assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "ERROR;0;PING;"
        finally:
            writer.close()
    assert not list(image_dir.glob("00_*.jpeg"))


@pytest.mark.asyncio
async def test_oversized_line_error_receipt_then_disconnect(rig):
    """超长无换行帧（>64KB 行限，#1096）：回 ERROR;0;LONG_LINE; 后断连——每条输入必有回执，不裸断。"""
    _, server, _, _ = rig
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        writer.write(b"A" * 70000)
        await writer.drain()
        assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "ERROR;0;LONG_LINE;"
        # 回执后服务端主动断连（帧失控，重连重新同步）
        assert await reader.readline() == b""
    finally:
        writer.close()


# ---------- 生命周期（issue #1100） ----------


@pytest.mark.asyncio
async def test_close_with_idle_client_returns_bounded(tmp_path):
    """#1100：close 时存在已连接未下发数据的客户端，close 有界返回（wait_closed 不挂起）。

    修复前 close() 快照 _writers 关闭已知写者后靠 server.wait_closed() 兜剩余——
    已 accept 但 handler 尚未登记的连接不在快照、readline 阻塞等客户端数据 →
    wait_closed 永不返回，关停链卡死。修复后 close_clients() 关闭权威集合，
    close 必有界返回、客户端随后收 EOF。
    """
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    server = create_vision_server(make_capture_service(world), image_dir, "127.0.0.1", 0)
    await server.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        # wait_for 兜底：若回归到 wait_closed 挂死路径则超时失败，而不是卡住测试
        await asyncio.wait_for(server.close(), timeout=2.0)
        assert await reader.readline() == b""  # close 后服务端主动断连
    finally:
        writer.close()
