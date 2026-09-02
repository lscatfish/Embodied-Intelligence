# SPDX-License-Identifier: Apache-2.0
"""日志查看器后端测试：归一化、历史读取、文件 tail、EAI_BOX ingest 解析。"""

from __future__ import annotations

import asyncio
import json

from embodied_agent.gui.logs.ingest import LogIngestServer, parse_ingest_message
from embodied_agent.gui.logs.reader import (
    infer_agent_level,
    list_log_files,
    normalize_entry,
    normalize_line,
    read_before,
    read_tail,
)
from embodied_agent.gui.logs.tail import FileLogTail, latest_log_file

# ─── 归一化 ───


def test_normalize_agent_entry():
    raw = {"time": "2026-07-24T10:00:00.000", "module": "robot", "action": "send", "data": "MOVEJ"}
    e = normalize_entry(raw, "agent")
    assert e["source"] == "agent"
    assert e["module"] == "robot"
    assert e["action"] == "send"
    assert e["message"] == "[robot] send: MOVEJ"
    assert e["level"] == "info"


def test_infer_agent_level():
    assert infer_agent_level("task1_error") == "error"
    assert infer_agent_level("connect_fail") == "warning"
    assert infer_agent_level("text_ignored") == "warning"
    assert infer_agent_level("send") == "info"


def test_normalize_speech_line_lowers_level():
    line = json.dumps(
        {"time": "2026-07-24T10:00:00.000", "level": "INFO", "message": "VAD speech start", "source": "speech"}
    )
    e = normalize_line(line, "speech")
    assert e["source"] == "speech"
    assert e["level"] == "info"  # 大写 -> 小写
    assert e["message"] == "VAD speech start"


def test_normalize_eai_box_entry():
    raw = {"time": "2026-07-24T10:00:00.000", "level": "warning", "message": "chunk gap"}
    e = normalize_entry(raw, "eai_box")
    assert e["source"] == "eai_box"
    assert e["level"] == "warning"
    assert e["message"] == "chunk gap"


def test_normalize_bad_line_falls_back_to_text():
    e = normalize_line("not json at all\n", "eai_box")
    assert e["source"] == "eai_box"
    assert e["level"] == "info"
    assert e["message"] == "not json at all"
    assert e["time"] == ""


# ─── 文件列出 / 读取 ───


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _agent_line(i):
    return json.dumps({"time": f"2026-07-24T10:00:{i:02d}.000", "module": "agent", "action": "send", "data": str(i)})


def test_list_log_files_classifies_by_prefix(tmp_path):
    _write(tmp_path / "20260724_100000.log", [_agent_line(0)])
    _write(
        tmp_path / "speech_20260724_100000.log",
        [json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "m", "source": "speech"})],
    )
    _write(
        tmp_path / "eai_box_20260724_100000.log",
        [json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "m", "source": "eai_box"})],
    )
    files = list_log_files(str(tmp_path))
    assert {f["source"] for f in files} == {"agent", "speech", "eai_box"}
    agent_files = list_log_files(str(tmp_path), "agent")
    assert all(f["source"] == "agent" for f in agent_files)
    assert all(not f["name"].startswith(("speech_", "eai_box_")) for f in agent_files)


def test_list_log_files_missing_dir(tmp_path):
    assert list_log_files(str(tmp_path / "nope")) == []


def test_list_log_files_ignores_console_capture(tmp_path):
    """console 捕获文件（console_speech_*）不属于任何日志源（issue #124）。

    它是 GUI 启动语音服务时的 stderr/stdout 崩溃取证文件，内容未经归一化；
    若被 speech_* glob 拾取会遮蔽结构化 JSONL，混进 agent 桶则是错误归因。
    """
    _write(tmp_path / "20260724_100000.log", [_agent_line(0)])
    _write(
        tmp_path / "speech_20260724_100000.log",
        [json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "m", "source": "speech"})],
    )
    _write(tmp_path / "console_speech_20260724_100000.log", ["raw console line"])
    for source in ("agent", "speech", "eai_box"):
        names = [f["name"] for f in list_log_files(str(tmp_path), source)]
        assert not any(n.startswith("console_") for n in names), source


def test_tail_latest_file_ignores_console_capture(tmp_path):
    """FileLogTail(speech_) 不得选中 console 捕获文件，即使它 mtime 更新（issue #124）。"""
    import os
    import time

    jsonl = _write(
        tmp_path / "speech_20260724_100000.log",
        [json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "m", "source": "speech"})],
    )
    console = _write(tmp_path / "console_speech_20260724_100001.log", ["raw console line"])
    # console 文件 mtime 人为调新：改名前它正是靠 mtime 最新遮蔽 JSONL 的
    newer = time.time() + 10
    os.utime(console, (newer, newer))
    assert latest_log_file(tmp_path, "speech_") == jsonl


def test_read_tail_returns_last_n(tmp_path):
    _write(tmp_path / "20260724_100000.log", [_agent_line(i) for i in range(20)])
    entries = read_tail(str(tmp_path), "agent", n=5)
    assert len(entries) == 5
    assert "19" in entries[-1]["message"]


def test_read_tail_n_zero_returns_empty(tmp_path):
    """tail=0 语义为 0 条：不得因 lines[-0:] == lines[0:] 反转成返回整块行（issue #1068）。

    大文件（>8192B 触发分块反读）与整文件都在 8192B 内的小文件两种形态都断言为空。
    """
    big = "\n".join(_agent_line(i) for i in range(200)) + "\n"  # 每行 ~200B -> >8192B
    assert len(big.encode("utf-8")) > 8192
    _write(tmp_path / "big.log", big.splitlines())
    assert read_tail(str(tmp_path), "agent", file="big.log", n=0) == []
    _write(tmp_path / "small.log", [_agent_line(i) for i in range(3)])
    assert read_tail(str(tmp_path), "agent", file="small.log", n=0) == []


def test_read_before_time_cursor(tmp_path):
    name = "20260724_100000.log"
    _write(tmp_path / name, [_agent_line(i) for i in range(10)])
    # 早于 10:00:05 的最近 3 条 -> 02, 03, 04（升序）
    entries = read_before(str(tmp_path), "agent", name, "2026-07-24T10:00:05.000", limit=3)
    assert len(entries) == 3
    assert "4" in entries[-1]["message"]
    assert entries[0]["message"].endswith("2")


def test_read_before_limit_zero_returns_empty(tmp_path):
    """limit=0 语义为 0 条：显式短路，与 _tail_lines 的 n<=0 口径一致（issue #1296）。"""
    name = "20260724_100000.log"
    _write(tmp_path / name, [_agent_line(i) for i in range(10)])
    assert read_before(str(tmp_path), "agent", name, "2026-07-24T10:00:05.000", limit=0) == []


def test_read_before_negative_limit_returns_empty(tmp_path):
    """负 limit 语义为 0 条：不得经 deque(maxlen=-1) 抛 ValueError（issue #1296）。"""
    name = "20260724_100000.log"
    _write(tmp_path / name, [_agent_line(i) for i in range(10)])
    assert read_before(str(tmp_path), "agent", name, "2026-07-24T10:00:05.000", limit=-1) == []


def test_read_tail_path_traversal_blocked(tmp_path):
    assert read_tail(str(tmp_path), "agent", file="../../etc/passwd", n=10) == []


# ─── FileLogTail ───


class _FakeGui:
    def __init__(self):
        self.pushed = []
        self.box_activity_count = 0

    def push_log(self, entry):
        self.pushed.append(entry)

    def note_eai_box_activity(self):
        self.box_activity_count += 1


def _speech_line(msg, t):
    return json.dumps({"time": t, "level": "info", "message": msg, "source": "speech"})


def _run_for(coro):
    asyncio.run(coro)


def test_file_log_tail_reads_increment(tmp_path, wait_until):
    gui = _FakeGui()
    path = tmp_path / "speech_20260724_100000.log"
    path.write_text(_speech_line("first", "2026-07-24T10:00:00.000") + "\n", encoding="utf-8")

    async def go():
        t = asyncio.create_task(FileLogTail(gui, tmp_path, "speech_", "speech", interval=0.05).run())
        # 等初始行已推（首个 tick 完成），追加新行才轮到「增量」语义
        await wait_until(lambda: "first" in [e["message"] for e in gui.pushed])
        with open(path, "a", encoding="utf-8") as f:
            f.write(_speech_line("second", "2026-07-24T10:00:01.000") + "\n")
        await wait_until(lambda: "second" in [e["message"] for e in gui.pushed])
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    _run_for(go())
    msgs = [e["message"] for e in gui.pushed]
    assert "first" in msgs
    assert "second" in msgs
    assert all(e["source"] == "speech" for e in gui.pushed)


def test_file_log_tail_handles_truncate(tmp_path, wait_until):
    gui = _FakeGui()
    path = tmp_path / "speech_20260724_100000.log"
    path.write_text(_speech_line("oldoldold", "2026-07-24T10:00:00.000") + "\n", encoding="utf-8")

    async def go():
        t = asyncio.create_task(FileLogTail(gui, tmp_path, "speech_", "speech", interval=0.05).run())
        # 等旧行已推（offset 已越过旧内容），truncate 才会触发 size < offset 的重置路径
        await wait_until(lambda: "oldoldold" in [e["message"] for e in gui.pushed])
        # truncate 为更短内容 -> size 缩小 -> offset 重置
        path.write_text(_speech_line("new", "2026-07-24T10:00:02.000") + "\n", encoding="utf-8")
        await wait_until(lambda: "new" in [e["message"] for e in gui.pushed])
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    _run_for(go())
    assert "new" in [e["message"] for e in gui.pushed]


def test_file_log_tail_switches_to_new_file(tmp_path, wait_until):
    gui = _FakeGui()
    old = tmp_path / "speech_20260724_100000.log"
    old.write_text(_speech_line("oldfile", "2026-07-24T10:00:00.000") + "\n", encoding="utf-8")

    async def go():
        t = asyncio.create_task(FileLogTail(gui, tmp_path, "speech_", "speech", interval=0.05).run())
        # 等旧文件行已推（tail 已锁定旧文件），新文件出现才轮到「轮转切换」语义
        await wait_until(lambda: "oldfile" in [e["message"] for e in gui.pushed])
        (tmp_path / "speech_20260724_110000.log").write_text(
            _speech_line("newfile", "2026-07-24T11:00:00.000") + "\n", encoding="utf-8"
        )
        await wait_until(lambda: "newfile" in [e["message"] for e in gui.pushed])
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    _run_for(go())
    assert "newfile" in [e["message"] for e in gui.pushed]


# ─── LogIngestServer 解析 / 落盘 ───


def test_ingest_parse_eai_box_json():
    entry = parse_ingest_message(
        json.dumps({"time": "2026-07-24T10:00:00.000", "level": "warning", "message": "gap", "source": "eai_box"})
    )
    assert entry["source"] == "eai_box"
    assert entry["level"] == "warning"
    assert entry["message"] == "gap"


def test_ingest_parse_bad_falls_back():
    entry = parse_ingest_message("garbage")
    assert entry["source"] == "eai_box"
    assert entry["level"] == "info"
    assert entry["message"] == "garbage"


def test_ingest_parse_bytes():
    entry = parse_ingest_message(b'{"time":"2026-07-24T10:00:00.000","level":"info","message":"b","source":"eai_box"}')
    assert entry["message"] == "b"


def test_ingest_parse_and_persist(tmp_path):
    gui = _FakeGui()
    srv = LogIngestServer(gui=gui, port=0, log_dir=str(tmp_path))
    entry = parse_ingest_message(
        json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "hello", "source": "eai_box"})
    )
    srv.persist(entry)
    gui.push_log(entry)
    assert len(gui.pushed) == 1
    assert gui.pushed[0]["message"] == "hello"
    assert srv.current_log_path is not None and srv.current_log_path.exists()
    parsed = json.loads(srv.current_log_path.read_text(encoding="utf-8").strip())
    assert parsed["source"] == "eai_box"
    assert parsed["message"] == "hello"


def test_ingest_close_releases_file_handle(tmp_path):
    """close 显式回收持久化文件句柄（issue #789）：幂等，且句柄释放后日志文件可删除。"""
    gui = _FakeGui()
    srv = LogIngestServer(gui=gui, port=0, log_dir=str(tmp_path))
    entry = parse_ingest_message(
        json.dumps({"time": "2026-07-24T10:00:00.000", "level": "info", "message": "close me", "source": "eai_box"})
    )
    srv.persist(entry)
    path = srv.current_log_path
    assert path is not None and path.exists()
    srv.close()
    srv.close()  # 幂等：二次 close 无副作用
    # 未释放的文件句柄在 Windows 上会锁定文件，unlink 须在 close 之后成功
    path.unlink()
    assert not path.exists()


def test_ingest_start_finally_closes_handle(tmp_path, monkeypatch):
    """start 停转路径（serve 异常）经 finally 自动回收文件句柄（issue #789）。"""
    gui = _FakeGui()
    srv = LogIngestServer(gui=gui, port=0, log_dir=str(tmp_path))
    entry = parse_ingest_message(
        json.dumps(
            {"time": "2026-07-24T10:00:00.000", "level": "info", "message": "finally close", "source": "eai_box"}
        )
    )
    srv.persist(entry)
    path = srv.current_log_path
    assert path is not None and path.exists()

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003 - serve 替身，任意签名
        raise OSError("端口占用")

    monkeypatch.setattr("embodied_agent.gui.logs.ingest.serve", _boom)
    _run_for(srv.start())  # serve 异常被采集，finally 回收句柄

    # 句柄随 start 停转已释放：日志文件可删除（Windows 上未关闭文件会被锁定）
    path.unlink()
    assert not path.exists()


def test_ingest_ws_end_to_end(tmp_path, wait_until):
    """端到端：起 WS 服务 -> 客户端推送 -> push_log 被调用 + 落盘。"""
    import socket

    from websockets.asyncio.client import connect as ws_connect

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    gui = _FakeGui()
    srv = LogIngestServer(gui=gui, port=port, log_dir=str(tmp_path))

    async def _connect_when_listening():
        """等服务监听的就绪信号：WS 握手成功即在听；拒连（OSError）则短间隔重试。"""
        deadline = asyncio.get_running_loop().time() + 2.0
        while True:
            try:
                return await ws_connect(f"ws://127.0.0.1:{port}/")
            except OSError:
                if asyncio.get_running_loop().time() >= deadline:
                    raise
                await asyncio.sleep(0.01)

    async def go():
        t = asyncio.create_task(srv.start())
        async with await _connect_when_listening() as ws:
            await ws.send(
                json.dumps(
                    {"time": "2026-07-24T10:00:00.000", "level": "info", "message": "via ws", "source": "eai_box"}
                )
            )
            await wait_until(lambda: any(e["message"] == "via ws" for e in gui.pushed))  # 等处理
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    _run_for(go())
    assert any(e["message"] == "via ws" for e in gui.pushed)
    assert gui.box_activity_count >= 1  # 每条推送都记为盒子存活证据（状态条被动探活）
    assert srv.current_log_path is not None and srv.current_log_path.exists()
