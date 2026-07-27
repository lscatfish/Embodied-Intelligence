"""分级日志机制测试：logged 装饰器 + AgentLogger level 透传。"""

from __future__ import annotations

import pytest

from embodied_agent.gui.log_reader import normalize_entry
from embodied_agent.gui.logger import AgentLogger
from embodied_agent.logging_utils import logged


class _DummyService:
    def __init__(self, logger=None):
        self._logger = logger

    @logged("robot")
    async def pick_at(self, pose: str) -> bool:
        return True

    @logged("vm", level="debug")
    async def send_raw(self, cmd: str) -> str:
        return "OK"

    @logged("robot")
    async def boom(self) -> None:
        raise ConnectionError("AUBO 未连接")

    @logged("robot")
    async def sync_value(self) -> int:
        return 42


@pytest.fixture
def logger(tmp_path):
    entries: list[dict] = []

    class FakeGui:
        def push_log(self, entry):
            entries.append(entry)

    lg = AgentLogger(str(tmp_path), gui=FakeGui())
    return lg, entries


class TestLoggedDecorator:
    @pytest.mark.asyncio
    async def test_call_and_result_logged(self, logger):
        lg, entries = logger
        svc = _DummyService(lg)
        assert await svc.pick_at("(0.3,-0.2)") is True
        actions = [e["data"] for e in entries if e["action"] == "pick_at"]
        assert any("调用" in d for d in actions)
        assert any("完成" in d and "True" in d and "ms" in d for d in actions)
        assert all(e["level"] == "info" for e in entries)

    @pytest.mark.asyncio
    async def test_debug_level(self, logger):
        lg, entries = logger
        svc = _DummyService(lg)
        await svc.send_raw("B_RED")
        assert all(e["level"] == "debug" for e in entries)

    @pytest.mark.asyncio
    async def test_exception_logged_as_error(self, logger):
        lg, entries = logger
        svc = _DummyService(lg)
        with pytest.raises(ConnectionError):
            await svc.boom()
        assert entries[0]["action"] == "boom"
        err = [e for e in entries if e["action"] == "boom_error"]
        assert len(err) == 1
        assert err[0]["level"] == "error"
        assert "AUBO 未连接" in err[0]["data"]

    @pytest.mark.asyncio
    async def test_no_logger_is_silent(self):
        svc = _DummyService(None)
        assert await svc.sync_value() == 42  # 无 logger 不报错、零开销


class TestLevelNormalization:
    def test_explicit_level_wins(self):
        entry = {"time": "t", "module": "robot", "action": "send_raw", "data": "调用 B_RED", "level": "debug"}
        assert normalize_entry(entry, "agent")["level"] == "debug"

    def test_legacy_entry_infers_level(self):
        """老格式（无 level 字段）仍按 action 后缀推断。"""
        entry = {"time": "t", "module": "agent", "action": "task1_error", "data": "x"}
        assert normalize_entry(entry, "agent")["level"] == "error"
        entry2 = {"time": "t", "module": "agent", "action": "wakeup", "data": "x"}
        assert normalize_entry(entry2, "agent")["level"] == "info"


class _CaptureSink:
    """实现 LogSink 契约的捕获 sink（测试用）。"""

    def __init__(self):
        self.records: list[tuple] = []

    def log(self, module, action, data, level="info"):
        self.records.append((module, action, data, level))


@pytest.fixture
def default_sink():
    """设置全局默认 sink 并在测试后清理（保证测试隔离）。"""
    from embodied_agent.logging_utils import set_default_sink

    sink = _CaptureSink()
    set_default_sink(sink)
    yield sink
    set_default_sink(None)


class TestLogAbstraction:
    """LogSink 契约 + get_logger 零样板 + @logged 不再静默。"""

    def test_get_logger_routes_to_default_sink(self, default_sink):
        from embodied_agent.logging_utils import get_logger

        get_logger("vision").log("detect", "调用 RED")
        assert default_sink.records == [("vision", "detect", "调用 RED", "info")]

    def test_get_logger_noop_without_sink(self):
        from embodied_agent.logging_utils import get_logger, set_default_sink

        set_default_sink(None)
        get_logger("vision").log("detect", "x")  # 无 sink → no-op，不报错

    @pytest.mark.asyncio
    async def test_logged_falls_back_to_default_sink(self, default_sink):
        """无注入 logger 时 @logged 回退默认 sink（不再静默漏日志）。"""
        svc = _DummyService(None)
        assert await svc.pick_at("(0.3,-0.2)") is True
        assert any(r[0] == "robot" and r[1] == "pick_at" for r in default_sink.records)

    @pytest.mark.asyncio
    async def test_injected_logger_takes_precedence(self, default_sink, logger):
        """注入了 self._logger 时优先用它，不走默认 sink。"""
        lg, entries = logger
        svc = _DummyService(lg)
        await svc.pick_at("(0.3,-0.2)")
        assert entries  # 注入的 AgentLogger 收到
        assert not any(r[1] == "pick_at" for r in default_sink.records)  # 默认 sink 未收到

    def test_loguru_sink_maps_level(self):
        from embodied_agent.logging_utils import LoguruSink

        captured = []

        class _FakeLoguru:
            def log(self, level, msg):
                captured.append((level, msg))

        sink = LoguruSink(_FakeLoguru())
        sink.log("speech", "tts", "合成", level="error")
        assert captured == [("ERROR", "[speech] tts: 合成")]

