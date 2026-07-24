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
