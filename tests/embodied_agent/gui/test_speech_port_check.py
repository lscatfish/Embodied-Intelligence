# SPDX-License-Identifier: Apache-2.0
"""语音端口占用检查（ops/speech/port_check.py）单测与 REST 路由测试。

替身只伪造 I/O（端口探测 / netstat PID 反查 / tasklist/ps 进程名反查），
报告组装逻辑走真实 SpeechPortChecker。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.gui.ops.speech import port_check
from embodied_agent.gui.ops.speech.service import LocalSpeechServiceManager
from embodied_agent.net.speech_endpoints import SPEECH_HTTP_PORT


@pytest.fixture
def manager(tmp_path):
    config = AppConfig(
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    return LocalSpeechServiceManager(config)


# ─── SpeechPortChecker 单元测试 ───


def test_check_reports_port_free(manager):
    with (
        patch("embodied_agent.gui.ops.speech.service.port_open", return_value=False),
        patch.object(manager, "find_pid_by_port", return_value=None),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["ok"] is True
    assert res["in_use"] is False
    assert res["pid"] is None
    assert res["process_name"] is None
    assert str(res["port"]) in res["msg"]
    assert "未被占用" in res["msg"]


def test_check_reports_external_occupier(manager):
    with (
        patch.object(manager, "find_pid_by_port", return_value=4321),
        patch.object(port_check, "process_name_by_pid", return_value="SpeechReleaseServer.exe"),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["in_use"] is True
    assert res["pid"] == 4321
    assert res["process_name"] == "SpeechReleaseServer.exe"
    assert "PID 4321" in res["msg"]
    assert "SpeechReleaseServer.exe" in res["msg"]


def test_check_reports_pid_without_name(manager):
    with (
        patch.object(manager, "find_pid_by_port", return_value=4321),
        patch.object(port_check, "process_name_by_pid", return_value=None),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["process_name"] is None
    assert "PID 4321" in res["msg"]


def test_check_reports_connectable_without_listener(manager):
    """端口可连但反查不到 LISTENING PID：如实报告疑似占用，不静默当空闲。"""
    with (
        patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True),
        patch.object(manager, "find_pid_by_port", return_value=None),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["in_use"] is True
    assert "疑似被占用" in res["msg"]


# ─── process_name_by_pid 解析 ───


def test_process_name_parses_windows_csv_and_filters_info_line():
    # tasklist 无匹配时输出不带引号的 "INFO: ..." 提示行，只有引号开头的才是 CSV 数据行
    stdout = 'INFO: 没有运行的任务匹配指定标准。\n"python.exe","4321","Console","1","10,000 K"\n'

    def fake_run(args, **kwargs):
        assert args[:3] == ["tasklist", "/FI", "PID eq 4321"]
        result = MagicMock()
        result.stdout = stdout
        return result

    with (
        patch.object(port_check.os, "name", "nt"),
        patch.object(port_check.subprocess, "run", side_effect=fake_run),
    ):
        assert port_check.process_name_by_pid(4321) == "python.exe"


def test_process_name_parses_posix_ps_output():
    def fake_run(args, **kwargs):
        assert args == ["ps", "-p", "4321", "-o", "comm="]
        result = MagicMock()
        result.stdout = "speech-server\n"
        return result

    with (
        patch.object(port_check.os, "name", "posix"),
        patch.object(port_check.subprocess, "run", side_effect=fake_run),
    ):
        assert port_check.process_name_by_pid(4321) == "speech-server"


def test_process_name_returns_none_when_no_match():
    def fake_run(args, **kwargs):
        result = MagicMock()
        result.stdout = "INFO: No tasks are running.\n"
        return result

    with (
        patch.object(port_check.os, "name", "nt"),
        patch.object(port_check.subprocess, "run", side_effect=fake_run),
    ):
        assert port_check.process_name_by_pid(999) is None


# ─── REST 路由 ───


def test_api_speech_port_check(client):
    with (
        patch.object(LocalSpeechServiceManager, "find_pid_by_port", return_value=4321, create=True),
        patch.object(port_check, "process_name_by_pid", return_value="python.exe"),
    ):
        resp = client.get("/api/speech/port-check")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["in_use"] is True
    assert body["pid"] == 4321
    assert body["process_name"] == "python.exe"
    assert body["port"] == SPEECH_HTTP_PORT
    assert "python.exe" in body["msg"]
