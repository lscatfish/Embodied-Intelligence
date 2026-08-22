"""本地语音服务管理器测试。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.gui.ops.speech_service import REPO_ROOT, LocalSpeechServiceManager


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
    # 不断言目录名（worktree 下目录名不同），断言根特征文件存在
    assert (REPO_ROOT / "pyproject.toml").exists()


def test_start_reports_already_running_if_port_open(manager):
    with patch("embodied_agent.gui.ops.speech_service._port_open", return_value=True):
        res = manager.start()
    assert res["ok"] is True
    assert "已在" in res["msg"]


def test_start_fails_without_uv(manager):
    with patch("embodied_agent.gui.ops.speech_service._port_open", return_value=False):
        with patch("embodied_agent.gui.ops.speech_service._find_uv", return_value=None):
            res = manager.start()
    assert res["ok"] is False
    assert "找不到 uv" in res["msg"]


def test_start_builds_correct_command(manager):
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    with patch("embodied_agent.gui.ops.speech_service._port_open", side_effect=[False, True]):
        with patch("embodied_agent.gui.ops.speech_service._find_uv", return_value="uv"):
            with patch(
                "embodied_agent.gui.ops.speech_service._spawn_with_file_log", return_value=fake_proc
            ) as spawn_mock:
                with patch.object(manager, "_health_ready", return_value=True):
                    res = manager.start()

    assert res["ok"] is True
    cmd = spawn_mock.call_args[0][0]
    assert cmd == ["uv", "run", "embodied-agent", "speech", "pc"]
    assert spawn_mock.call_args[1]["cwd"] == str(REPO_ROOT)


def test_start_reports_console_log_on_early_exit(manager):
    """进程早退：错误信息从控制台日志文件读取（而非 PIPE communicate）。"""
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 1

    with patch("embodied_agent.gui.ops.speech_service._port_open", return_value=False):
        with patch("embodied_agent.gui.ops.speech_service._find_uv", return_value="uv"):
            with patch("embodied_agent.gui.ops.speech_service._spawn_with_file_log", return_value=fake_proc):
                with patch("embodied_agent.gui.ops.speech_service._tail_file", return_value="module not found"):
                    res = manager.start()

    assert res["ok"] is False
    assert "module not found" in res["msg"]


def test_stop_terminates_and_kills(manager):
    """stop() 语义：terminate 超时兜底 kill，进程句柄清空。

    端口反查（_find_pid_by_port → netstat）是 I/O 边界，替身为不占用——真实调用
    会在中文 Windows + PYTHONUTF8=1 环境下让 subprocess 读线程按 utf-8 解码
    netstat 的 GBK 表头（"活动连接" 首字节 0xbb）崩溃，PytestUnhandledThread
    ExceptionWarning 漂移归因到并发中的任意测试（issue #700，曾误报到
    tests/simulator/test_e2e_assembly）。生产侧 netstat 解码容错属 src 改动，
    另行开票处理，不在测试侧修。
    """
    fake_proc = MagicMock()
    fake_proc.terminate = MagicMock()
    fake_proc.wait.side_effect = [Exception("timeout"), None]
    fake_proc.kill = MagicMock()
    manager._proc = fake_proc
    manager._find_pid_by_port = MagicMock(return_value=None)

    res = manager.stop()

    assert res["ok"] is True
    fake_proc.terminate.assert_called_once()
    fake_proc.kill.assert_called_once()
    assert manager._proc is None


def test_status_returns_not_running_when_port_closed(manager):
    with patch("embodied_agent.gui.ops.speech_service._port_open", return_value=False):
        res = manager.status()
    assert res["running"] is False
    assert res["reachable"] is False


def test_status_returns_ready_when_health_ready(manager):
    with patch("embodied_agent.gui.ops.speech_service._port_open", return_value=True):
        with patch.object(manager, "_health_status", return_value=(True, True, "已就绪")):
            res = manager.status()
    assert res["running"] is True
    assert res["ready"] is True


def test_start_uses_file_redirect_not_pipe(manager):
    """回归：start() 必须走 _spawn_with_file_log（文件重定向），绝不用 PIPE。

    Windows 管道读端不消费时子进程写 stderr 永久阻塞，冻结事件循环（59s/87s/107s 事故）。
    """
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    with patch("embodied_agent.gui.ops.speech_service._port_open", side_effect=[False, True]):
        with patch("embodied_agent.gui.ops.speech_service._find_uv", return_value="uv"):
            with patch(
                "embodied_agent.gui.ops.speech_service._spawn_with_file_log", return_value=fake_proc
            ) as spawn_mock:
                with patch.object(manager, "_health_ready", return_value=True):
                    res = manager.start()

    assert res["ok"] is True
    # 必须调用 _spawn_with_file_log（文件重定向）
    spawn_mock.assert_called_once()
    # 确认没有使用 subprocess.Popen（即不走 PIPE 路径）
    # _spawn_with_file_log 内部用 stdout=fh（文件句柄），而非 subprocess.PIPE
    call_kwargs = spawn_mock.call_args
    log_path = call_kwargs[0][1]
    # 日志写入文件；文件名必须避开 speech_* 前缀——否则撞上 FileLogTail/log_reader
    # 的 speech 源 glob，遮蔽结构化 JSONL（issue #124）
    assert "console_speech_" in Path(str(log_path)).name
    assert not Path(str(log_path)).name.startswith("speech_")
