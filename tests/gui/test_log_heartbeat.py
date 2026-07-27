"""心跳日志降级测试：hb alive / pc hb alive → debug（文件保留、Web 默认隐藏）。

关键约束：降级只作用于归一化后的 level；event loop lag/frozen 等
warning/error 不命中白名单，必须原样上浮（看门狗取证链路不受影响）。
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from embodied_agent.gui.log_ingest import LogIngestServer
from embodied_agent.gui.log_reader import normalize_entry, normalize_line


def _speech_line(message: str, level: str = "INFO") -> str:
    return json.dumps({"time": "2026-07-27T10:00:00.000", "level": level, "message": message})


class TestHeartbeatDowngrade:
    """双心跳 info → debug。"""

    def test_eai_box_heartbeat_downgraded(self):
        e = normalize_entry({"time": "2026-07-27T10:00:00.000", "level": "info", "message": "hb alive"}, "eai_box")
        assert e["level"] == "debug"

    def test_speech_heartbeat_downgraded(self):
        e = normalize_line(_speech_line("pc hb alive"), "speech")
        assert e["level"] == "debug"

    def test_plaintext_heartbeat_downgraded(self):
        """坏消息降级为纯文本的路径同样识别心跳（tail/ingest 都可能遇到非 JSON 行）。"""
        e = normalize_line("hb alive", "eai_box")
        assert e["level"] == "debug"

    def test_ingest_parse_heartbeat_downgraded(self, tmp_path):
        server = LogIngestServer(MagicMock(), port=0, log_dir=str(tmp_path))
        entry = server._parse(json.dumps({"time": "2026-07-27T10:00:00.000", "level": "info", "message": "hb alive"}))
        assert entry["level"] == "debug"


class TestWatchdogAlarmsNotAffected:
    """看门狗告警（lag/frozen）与正常业务日志不受降级影响。"""

    def test_event_loop_lag_warning_kept(self):
        e = normalize_line(_speech_line("event loop lag: 1.23s", "WARNING"), "speech")
        assert e["level"] == "warning"
        assert e["message"] == "event loop lag: 1.23s"

    def test_event_loop_frozen_error_kept(self):
        e = normalize_line(_speech_line("event loop frozen 16.0s, thread stacks dumped", "ERROR"), "speech")
        assert e["level"] == "error"

    def test_normal_info_kept(self):
        e = normalize_line(_speech_line("wakeup detected"), "speech")
        assert e["level"] == "info"

    def test_agent_source_not_affected(self):
        """agent 源不走心跳白名单（AgentLogger 无心跳）。"""
        raw = {"time": "2026-07-27T10:00:00.000", "module": "robot", "action": "send", "data": "MOVEJ"}
        e = normalize_entry(raw, "agent")
        assert e["level"] == "info"
