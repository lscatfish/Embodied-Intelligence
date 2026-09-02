# SPDX-License-Identifier: Apache-2.0
"""本地语音服务管理器测试。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.gui.ops.speech import service as speech_service
from embodied_agent.gui.ops.speech.service import REPO_ROOT, LocalSpeechServiceManager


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
    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True):
        res = manager.start()
    assert res["ok"] is True
    assert "已在" in res["msg"]


def test_start_fails_without_uv(manager):
    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=False):
        with patch("embodied_agent.gui.ops.speech.service.find_uv", return_value=None):
            res = manager.start()
    assert res["ok"] is False
    assert "找不到 uv" in res["msg"]


def test_start_builds_correct_command(manager):
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    with patch("embodied_agent.gui.ops.speech.service.port_open", side_effect=[False, True]):
        with patch("embodied_agent.gui.ops.speech.service.find_uv", return_value="uv"):
            with patch(
                "embodied_agent.gui.ops.speech.service.spawn_with_file_log", return_value=fake_proc
            ) as spawn_mock:
                with patch.object(manager, "health_ready", return_value=True):
                    res = manager.start()

    assert res["ok"] is True
    cmd = spawn_mock.call_args[0][0]
    assert cmd == ["uv", "run", "embodied-agent", "speech", "pc"]
    assert spawn_mock.call_args[1]["cwd"] == str(REPO_ROOT)


def test_start_reports_console_log_on_early_exit(manager):
    """进程早退：错误信息从控制台日志文件读取（而非 PIPE communicate）。"""
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 1

    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=False):
        with patch("embodied_agent.gui.ops.speech.service.find_uv", return_value="uv"):
            with patch("embodied_agent.gui.ops.speech.service.spawn_with_file_log", return_value=fake_proc):
                with patch("embodied_agent.gui.ops.speech.service.tail_file", return_value="module not found"):
                    res = manager.start()

    assert res["ok"] is False
    assert "module not found" in res["msg"]


def test_stop_terminates_and_kills(manager):
    """stop() 语义：terminate 超时兜底 kill，进程句柄清空。

    端口反查（find_pid_by_port → netstat）是 I/O 边界，替身为不占用——真实调用
    会拉起系统命令（netstat/lsof 不进单测）。netstat 的解码容错（GBK 表头坏字节
    不炸）由 test_find_pid_by_port_tolerates_gbk_bad_bytes 锁，本测试只锁 stop 语义。
    """
    fake_proc = MagicMock()
    fake_proc.terminate = MagicMock()
    fake_proc.wait.side_effect = [Exception("timeout"), None]
    fake_proc.kill = MagicMock()
    manager.proc = fake_proc
    manager.find_pid_by_port = MagicMock(return_value=None)

    res = manager.stop()

    assert res["ok"] is True
    fake_proc.terminate.assert_called_once()
    fake_proc.kill.assert_called_once()
    assert manager.proc is None


def test_stop_reports_failure_when_kill_command_fails(manager):
    """taskkill/kill 返回非零（权限不足/PID 已失效/进程受保护）→ stop 不误报已停止。

    _kill_by_port 此前从不检查 returncode，杀失败仍返回 True，stop() 轮询后无条件
    报 ok=True（issue #1070）。本测试锁：returncode 非零 → 走 killed=False 分支，
    端口仍占 → 如实返回 ok=False。
    """
    manager.find_pid_by_port = MagicMock(return_value=4321)

    class _FailedRun:
        returncode = 5

    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True):
        with patch.object(speech_service.subprocess, "run", return_value=_FailedRun()):
            with patch("embodied_agent.gui.ops.speech.service.time.sleep") as sleep_mock:
                res = manager.stop()

    assert res["ok"] is False
    assert "停止失败" in res["msg"]
    # returncode 失败路径不进入端口轮询（killed=False 直接收口），不 sleep
    sleep_mock.assert_not_called()


def test_stop_reports_failure_when_port_stays_occupied(manager):
    """taskkill 成功但 5s 轮询后端口仍未释放 → stop 如实报失败（issue #1070）。

    锁：killed=True 分支轮询耗尽 20 次仍未见端口释放时，必须返回 ok=False，
    不能像旧实现那样无条件返回"语音服务已停止"。
    """
    manager.find_pid_by_port = MagicMock(return_value=4321)

    class _OkRun:
        returncode = 0

    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True):
        with patch.object(speech_service.subprocess, "run", return_value=_OkRun()):
            with patch("embodied_agent.gui.ops.speech.service.time.sleep") as sleep_mock:
                res = manager.stop()

    assert res["ok"] is False
    assert "停止失败" in res["msg"]
    assert sleep_mock.call_count == 20  # 5s 轮询完整耗尽


def test_stop_ok_when_port_released(manager):
    """taskkill 成功且端口随后释放 → stop 返回 ok=True（正常路径回归，勿破坏 #438 语义）。"""
    manager.find_pid_by_port = MagicMock(return_value=4321)

    class _OkRun:
        returncode = 0

    with patch("embodied_agent.gui.ops.speech.service.port_open", side_effect=[True, True, False]):
        with patch.object(speech_service.subprocess, "run", return_value=_OkRun()):
            with patch("embodied_agent.gui.ops.speech.service.time.sleep") as sleep_mock:
                res = manager.stop()

    assert res["ok"] is True
    assert "已停止" in res["msg"]
    assert "PID 4321" in res["msg"]
    assert sleep_mock.call_count == 2  # 第 3 次探测端口已释放，提前结束轮询


def test_find_pid_by_port_tolerates_gbk_bad_bytes(manager):
    """netstat 输出的 GBK 表头坏字节不炸解码、TCP 行 PID 照常解析（issue #711）。

    替身只伪造 I/O 命令本身（netstat → 打印同形状字节的 python -c），生产传给
    subprocess 的解码参数（text/errors="replace"）经 kwargs 透传真实作用于解码
    路径——PYTHONUTF8=1 下若无 errors="replace"，GBK 表头（「活动连接」首字节
    0xbb）会让读线程按 utf-8 解码抛异常、异常被吞后 PID 恒 None，本测试即红。
    """
    gbk_header = "活动连接".encode("gbk") + b"\r\n\r\n"
    tcp_line = b"  TCP    0.0.0.0:8765    0.0.0.0:0    LISTENING    4321\r\n"
    payloads = {
        # Windows netstat 分支：GBK 表头 + ASCII TCP 行
        "netstat": gbk_header + tcp_line,
        # POSIX lsof 分支：ASCII PID
        "lsof": b"4321\n",
    }
    captured_kwargs = {}
    real_run = subprocess.run  # patch 前保存真实入口（fake 内调用，防 mock 自递归）

    def fake_run(args, **kwargs):
        tool = "netstat" if args[0] == "netstat" else "lsof"
        captured_kwargs.update(kwargs)
        code = "import sys; sys.stdout.buffer.write(%r)" % payloads[tool]
        return real_run([sys.executable, "-c", code], **kwargs)

    with patch.object(speech_service.subprocess, "run", side_effect=fake_run):
        assert manager.find_pid_by_port() == 4321
    # 解码容错参数显式存在（回归防线：删除 errors="replace" 即红）
    assert captured_kwargs.get("errors") == "replace"


def test_status_returns_not_running_when_port_closed(manager):
    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=False):
        res = manager.status()
    assert res["running"] is False
    assert res["reachable"] is False


def test_status_returns_ready_when_health_ready(manager):
    with patch("embodied_agent.gui.ops.speech.service.port_open", return_value=True):
        with patch.object(manager, "health_status", return_value=(True, True, "已就绪")):
            res = manager.status()
    assert res["running"] is True
    assert res["ready"] is True


def test_start_uses_file_redirect_not_pipe(manager):
    """回归：start() 必须走 spawn_with_file_log（文件重定向），绝不用 PIPE。

    Windows 管道读端不消费时子进程写 stderr 永久阻塞，冻结事件循环（59s/87s/107s 事故）。
    """
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    with patch("embodied_agent.gui.ops.speech.service.port_open", side_effect=[False, True]):
        with patch("embodied_agent.gui.ops.speech.service.find_uv", return_value="uv"):
            with patch(
                "embodied_agent.gui.ops.speech.service.spawn_with_file_log", return_value=fake_proc
            ) as spawn_mock:
                with patch.object(manager, "health_ready", return_value=True):
                    res = manager.start()

    assert res["ok"] is True
    # 必须调用 spawn_with_file_log（文件重定向）
    spawn_mock.assert_called_once()
    # 确认没有使用 subprocess.Popen（即不走 PIPE 路径）
    # spawn_with_file_log 内部用 stdout=fh（文件句柄），而非 subprocess.PIPE
    call_kwargs = spawn_mock.call_args
    log_path = call_kwargs[0][1]
    # 日志写入文件；文件名必须避开 speech_* 前缀——否则撞上 FileLogTail/log_reader
    # 的 speech 源 glob，遮蔽结构化 JSONL（issue #124）
    assert "console_speech_" in Path(str(log_path)).name
    assert not Path(str(log_path)).name.startswith("speech_")
