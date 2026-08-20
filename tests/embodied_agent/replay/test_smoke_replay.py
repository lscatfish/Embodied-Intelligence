"""冒烟服务回放扩展的协议契约测试（issue #174）。

- VM 侧：从管线测试集目录（timeline.json + photos/）装载回放池，CAPTURE 按时间线序喂图，
  每张照片带点位归属、耗尽回 FAILED；
- aubo 侧：指令环形日志记录（指令→响应），HTTP /api/commands 可查询、可按指令过滤。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import pytest_asyncio

# 让 tools/ 可 import（与 tests/embodied_agent/agent 冒烟测试同一惯例）
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))

# vm_smoke_server 经 main.py 加载（dataclass 需要 sys.modules 可查找，同 test_vm_client.py 惯例）
_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[3] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)

from aubo_smoke_server.server import start_tcp_server  # noqa: E402
from aubo_smoke_server.state import ArmState  # noqa: E402
from aubo_smoke_server.web import create_web_app, start_web_server  # noqa: E402
from vm_smoke_server.replay import load_replay_pool  # noqa: E402

from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

_JPEG_SOI = b"\xff\xd8\xff\xe0"  # 最小合法 JPEG 头（stage 校验只看 SOI）


def _make_dataset(root: Path) -> Path:
    """物化一个最小管线测试集目录：timeline.json + 两张照片（顺序与文件名相反，验证按事件序）。"""
    ds = root / "dataset"
    (ds / "photos").mkdir(parents=True)
    (ds / "photos" / "00_20260801113900000.jpg").write_bytes(_JPEG_SOI + b"SECOND")
    (ds / "photos" / "00_20260801114000000.jpg").write_bytes(_JPEG_SOI + b"FIRST")
    timeline = {
        "photos": [
            # capture_event_idx 决定回放顺序：后者（文件名大）反而是第 0 个事件
            {"filename": "00_20260801113900000.jpg", "waypoint": TARGET_AREA_OBS, "capture_event_idx": 5},
            {"filename": "00_20260801114000000.jpg", "waypoint": SOURCE_AREA_OBS, "capture_event_idx": 2},
        ],
        "events": [],
    }
    (ds / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
    return ds


def _make_vm_server(tmp_path: Path):
    server = smoke.VmSmokeServer(("127.0.0.1", 0), smoke.Scene({}), "block", image_dir=str(tmp_path / "images"))
    return server


def test_replay_pool_loads_ordered_by_capture_event(tmp_path: Path) -> None:
    """回放池按时间线事件序（而非文件名序）装载，且每张照片带点位。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    state = load_replay_pool(server, ds)
    assert state["source"] == "custom"
    assert state["total"] == 2
    first, second = state["items"]
    assert first["name"] == "00_20260801114000000.jpg"
    assert first["waypoint"] == SOURCE_AREA_OBS
    assert second["name"] == "00_20260801113900000.jpg"
    assert second["waypoint"] == TARGET_AREA_OBS
    server.server_close()


def test_replay_capture_serves_in_order_then_fails(tmp_path: Path) -> None:
    """CAPTURE 按序喂图，耗尽回 FAILED 不写图。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    load_replay_pool(server, ds)
    resp1, path1 = server.perform_capture()
    resp2, path2 = server.perform_capture()
    assert resp1.startswith(b"SUCCESS") and resp2.startswith(b"SUCCESS")
    assert path1.read_bytes() == _JPEG_SOI + b"FIRST"
    assert path2.read_bytes() == _JPEG_SOI + b"SECOND"
    resp3, path3 = server.perform_capture()
    assert resp3.startswith(b"FAILED") and path3 is None
    server.server_close()


def test_replay_missing_photo_file_raises(tmp_path: Path) -> None:
    """清单引用的照片文件缺失时报错而非静默。"""
    ds = _make_dataset(tmp_path)
    (ds / "photos" / "00_20260801113900000.jpg").unlink()
    server = _make_vm_server(tmp_path)
    with pytest.raises(FileNotFoundError):
        load_replay_pool(server, ds)
    server.server_close()


def test_replay_pool_order_resequences_photos(tmp_path: Path) -> None:
    """order 参数按给定文件名序重剪回放池（业务 CAPTURE 事件序演进，issue #188）。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    state = load_replay_pool(server, ds, order=["00_20260801113900000.jpg", "00_20260801114000000.jpg"])
    first, second = state["items"]
    assert first["name"] == "00_20260801113900000.jpg"
    assert first["waypoint"] == TARGET_AREA_OBS  # 点位归属随照片走，不因重排错位
    assert second["name"] == "00_20260801114000000.jpg"
    assert second["waypoint"] == SOURCE_AREA_OBS
    server.server_close()


def test_replay_pool_order_must_be_complete_permutation(tmp_path: Path) -> None:
    """order 与过滤后照片集合不一致时报错而非静默喂错图。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    with pytest.raises(ValueError, match="order"):
        load_replay_pool(server, ds, order=["00_20260801113900000.jpg"])  # 缺一张
    with pytest.raises(ValueError, match="order"):
        load_replay_pool(server, ds, order=["00_20260801113900000.jpg", "nonexistent.jpg"])
    server.server_close()


def test_replay_pool_repeat_filenames_serves_twice(tmp_path: Path) -> None:
    """repeat_filenames 的照片各喂两次（复测双帧确认，issue #193），不影响其余照片序。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    state = load_replay_pool(server, ds, repeat_filenames={"00_20260801114000000.jpg"})
    assert state["total"] == 3
    names = [item["name"] for item in state["items"]]
    assert names == ["00_20260801114000000.jpg", "00_20260801114000000.jpg", "00_20260801113900000.jpg"]
    server.server_close()


def test_replay_pool_repeat_filenames_unknown_raises(tmp_path: Path) -> None:
    """repeat_filenames 含过滤后照片中不存在的文件名时报错而非静默喂错图。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    with pytest.raises(ValueError, match="repeat_filenames"):
        load_replay_pool(server, ds, repeat_filenames={"nonexistent.jpg"})
    server.server_close()


def test_replay_pool_drop_filenames_excludes_photos(tmp_path: Path) -> None:
    """drop_filenames 按文件名剔除单张照片（一图多色建图后冗余录制照，issue #208）。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    state = load_replay_pool(server, ds, drop_filenames={"00_20260801114000000.jpg"})
    assert state["total"] == 1
    assert state["items"][0]["name"] == "00_20260801113900000.jpg"
    server.server_close()


def test_replay_pool_drop_filenames_unknown_raises(tmp_path: Path) -> None:
    """drop_filenames 含过滤后照片中不存在的文件名时报错而非静默喂错图。"""
    ds = _make_dataset(tmp_path)
    server = _make_vm_server(tmp_path)
    with pytest.raises(ValueError, match="drop_filenames"):
        load_replay_pool(server, ds, drop_filenames={"nonexistent.jpg"})
    server.server_close()


# ---------- aubo 指令日志 ----------


async def _send_recv(port: int, command: str) -> str:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write((command + "\n").encode("ascii"))
    await writer.drain()
    response = (await reader.readline()).decode("ascii").strip()
    writer.close()
    await writer.wait_closed()
    return response


@pytest_asyncio.fixture()
async def aubo_pair(tmp_path):
    """aubo 冒烟 TCP + HTTP 控制面（ephemeral ports）。"""
    state = ArmState()
    tcp = await start_tcp_server(state, "127.0.0.1", 0)
    tcp_port = tcp.sockets[0].getsockname()[1]
    runner = await start_web_server(create_web_app(state, str(tmp_path / "presets.json")), "127.0.0.1", 0)
    http_port = runner.addresses[0][1]
    yield state, tcp_port, http_port
    tcp.close()
    await tcp.wait_closed()
    await runner.cleanup()


async def _http_get_json(http_port: int, path: str) -> dict:
    reader, writer = await asyncio.open_connection("127.0.0.1", http_port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode("ascii"))
    await writer.drain()
    raw = await reader.read()
    writer.close()
    body = raw.split(b"\r\n\r\n", 1)[1]
    # aiohttp 可能用 chunked 编码；本测试的响应小，按 Content-Length 直读或去 chunk 头
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        # chunked：首行为十六进制长度
        _, _, rest = body.partition(b"\r\n")
        payload = rest.split(b"\r\n")[0]
        return json.loads(payload)


@pytest.mark.asyncio
async def test_command_log_records_and_http_query(aubo_pair) -> None:
    """指令按序记录（含响应），HTTP 可查、可按指令名过滤。"""
    _, tcp_port, http_port = aubo_pair
    await _send_recv(tcp_port, "GETPOSE")
    await _send_recv(tcp_port, "GRIP")
    await _send_recv(tcp_port, "RELEASE")

    doc = await _http_get_json(http_port, "/api/commands")
    commands = [e["command"] for e in doc["commands"]]
    assert commands[:3] == ["GETPOSE", "GRIP", "RELEASE"]
    assert doc["commands"][1]["response"] == "OK"
    assert "time" in doc["commands"][0]

    filtered = await _http_get_json(http_port, "/api/commands?cmd=GRIP")
    assert [e["command"] for e in filtered["commands"]] == ["GRIP"]


@pytest.mark.asyncio
async def test_command_log_ring_buffer_bounded(aubo_pair) -> None:
    """环形日志有界（默认上限），不无限膨胀。"""
    state, tcp_port, _ = aubo_pair
    for _ in range(5):
        await _send_recv(tcp_port, "GETPOSE")
    assert len(state.command_log) == 5
    assert state.command_log.maxlen is not None
