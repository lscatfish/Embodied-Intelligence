# SPDX-License-Identifier: Apache-2.0
"""语音端口占用检查（ops/speech/port_check.py）单测与 REST 路由测试。

替身只伪造 I/O（端口探测 / netstat PID 反查 / tasklist/ps 进程名反查 /
空闲端口 bind 探测），报告组装逻辑走真实 SpeechPortChecker。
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
        patch.object(port_check, "suggest_free_port") as probe,
    ):
        res = port_check.SpeechPortChecker(manager).check()
    probe.assert_not_called()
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
        patch.object(port_check, "suggest_free_port", return_value=9766),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["in_use"] is True
    assert res["pid"] == 4321
    assert res["process_name"] == "SpeechReleaseServer.exe"
    assert "PID 4321" in res["msg"]
    assert "SpeechReleaseServer.exe" in res["msg"]
    assert "建议改用空闲端口 9766" in res["msg"]
    assert "不会自动修改配置" in res["msg"]


def test_check_reports_pid_without_name(manager):
    with (
        patch.object(manager, "find_pid_by_port", return_value=4321),
        patch.object(port_check, "process_name_by_pid", return_value=None),
        patch.object(port_check, "suggest_free_port", return_value=None),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["process_name"] is None
    assert "PID 4321" in res["msg"]


def test_check_reports_connectable_without_listener(manager):
    """端口可连但反查不到 LISTENING PID：如实报告疑似占用，不静默当空闲。"""
    with (
        patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True),
        patch.object(manager, "find_pid_by_port", return_value=None),
        patch.object(port_check, "suggest_free_port", return_value=9766),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert res["in_use"] is True
    assert "疑似被占用" in res["msg"]
    assert "建议改用空闲端口 9766" in res["msg"]


def test_check_occupied_without_free_candidate_keeps_msg(manager):
    """近邻端口全被占：不附建议，原占用消息照常返回。"""
    with (
        patch.object(manager, "find_pid_by_port", return_value=4321),
        patch.object(port_check, "process_name_by_pid", return_value="other.exe"),
        patch.object(port_check, "suggest_free_port", return_value=None),
    ):
        res = port_check.SpeechPortChecker(manager).check()
    assert "PID 4321" in res["msg"]
    assert "建议改用空闲端口" not in res["msg"]


# ─── suggest_free_port bind 探测 ───


def test_suggest_free_port_skips_unbindable_candidates():
    """前两个候选 bind 失败（被占），第三个成功即返回。"""
    tried: list[int] = []

    class FakeSocket:
        def __init__(self, *args):
            self._port = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def bind(self, addr):
            tried.append(addr[1])
            if len(tried) <= 2:
                raise OSError(10048, "address already in use")

    with patch.object(port_check.socket, "socket", FakeSocket):
        assert port_check.suggest_free_port(9765) == 9768
    assert tried == [9766, 9767, 9768]


def test_suggest_free_port_returns_none_when_all_tried():
    class FakeSocket:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def bind(self, addr):
            raise OSError(10048, "address already in use")

    with patch.object(port_check.socket, "socket", FakeSocket):
        assert port_check.suggest_free_port(9765, tries=3) is None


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
        patch.object(port_check, "suggest_free_port", return_value=9766),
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
    assert "建议改用空闲端口 9766" in body["msg"]
