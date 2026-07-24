"""本地语音服务管理器测试。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.gui.speech_service import REPO_ROOT, LocalSpeechServiceManager


@pytest.fixture
def manager(tmp_path):
    config = AppConfig(
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
        speech_url="http://127.0.0.1:8765",
    )
    return LocalSpeechServiceManager(config)


def test_manager_uses_repo_root_as_cwd(manager):
    assert REPO_ROOT.name == "Embodied-Intelligence"


def test_start_reports_already_running_if_port_open(manager):
    with patch("embodied_agent.gui.speech_service._port_open", return_value=True):
        res = manager.start()
    assert res["ok"] is True
    assert "已在" in res["msg"]


def test_start_fails_without_uv(manager):
    with patch("embodied_agent.gui.speech_service._port_open", return_value=False):
        with patch("embodied_agent.gui.speech_service._find_uv", return_value=None):
            res = manager.start()
    assert res["ok"] is False
    assert "找不到 uv" in res["msg"]


def test_start_builds_correct_command(manager):
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.communicate.return_value = (b"", b"")
    fake_proc.terminate = MagicMock()
    fake_proc.wait = MagicMock()

    with patch("embodied_agent.gui.speech_service._port_open", side_effect=[False, True]):
        with patch("embodied_agent.gui.speech_service._find_uv", return_value="uv"):
            with patch("embodied_agent.gui.speech_service.subprocess.Popen", return_value=fake_proc) as popen_mock:
                with patch.object(manager, "_health_ready", return_value=True):
                    res = manager.start()

    assert res["ok"] is True
    cmd = popen_mock.call_args[0][0]
    assert cmd == ["uv", "run", "embodied-agent", "speech", "pc"]
    assert popen_mock.call_args[1]["cwd"] == str(REPO_ROOT)


def test_start_captures_stderr_on_early_exit(manager):
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 1
    fake_proc.communicate.return_value = (b"", b"module not found")

    with patch("embodied_agent.gui.speech_service._port_open", return_value=False):
        with patch("embodied_agent.gui.speech_service._find_uv", return_value="uv"):
            with patch("embodied_agent.gui.speech_service.subprocess.Popen", return_value=fake_proc):
                res = manager.start()

    assert res["ok"] is False
    assert "module not found" in res["msg"]


def test_stop_terminates_and_kills(manager):
    fake_proc = MagicMock()
    fake_proc.terminate = MagicMock()
    fake_proc.wait.side_effect = [Exception("timeout"), None]
    fake_proc.kill = MagicMock()
    manager._proc = fake_proc

    res = manager.stop()

    assert res["ok"] is True
    fake_proc.terminate.assert_called_once()
    fake_proc.kill.assert_called_once()
    assert manager._proc is None


def test_status_returns_not_running_when_port_closed(manager):
    with patch("embodied_agent.gui.speech_service._port_open", return_value=False):
        res = manager.status()
    assert res["running"] is False
    assert res["reachable"] is False


def test_status_returns_ready_when_health_ready(manager):
    with patch("embodied_agent.gui.speech_service._port_open", return_value=True):
        with patch.object(manager, "_health_status", return_value=(True, True, "已就绪")):
            res = manager.status()
    assert res["running"] is True
    assert res["ready"] is True
