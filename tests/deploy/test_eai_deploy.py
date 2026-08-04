"""EAI_BOX 一键部署模块测试（单元，不连真实盒子）。"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

from embodied_agent.gui.ops.eai_deploy import (
    _SKIP_NAMES,
    LOCAL_DIST,
    PEER_SERVICE_NAME,
    SERVICE_NAME,
    UNIT_TEMPLATE,
    EaiBoxDeployer,
    _spawn_with_file_log,
    _systemctl_cmd,
    _tail_file,
)


def _fake_ssh_client(commands: list[str]) -> MagicMock:
    """记录 exec_command 命令并恒返回成功的假 SSH 客户端。"""

    def exec_command(cmd, timeout=None):
        commands.append(cmd)
        stdout = MagicMock()
        stderr = MagicMock()
        stdout.read.return_value = b""
        stderr.read.return_value = b""
        stdout.channel.recv_exit_status.return_value = 0
        return MagicMock(), stdout, stderr

    client = MagicMock()
    client.exec_command = exec_command
    return client


def test_unit_template_execstart():
    unit = UNIT_TEMPLATE.format(remote_dir="/home/u/MyProj/bridge_dist")
    assert "ExecStart=/home/u/MyProj/bridge_dist/venv/bin/python /home/u/MyProj/bridge_dist/eai_bridge.py" in unit
    assert "Restart=always" in unit
    assert "WantedBy=default.target" in unit


def test_unit_template_conflicts_peer():
    """issue #237：bridge 与 speech 两语音服务互斥，unit 声明 Conflicts 防手动 start 并存。"""
    assert f"Conflicts={PEER_SERVICE_NAME}" in UNIT_TEMPLATE
    assert PEER_SERVICE_NAME == "eai-speech.service"


def test_install_service_disables_peer():
    """issue #237：部署 bridge 时停用对端 speech 服务（对端未安装也不阻塞部署）。"""
    commands: list[str] = []
    deployer = EaiBoxDeployer("10.0.0.1", "u", "p")
    deployer._client = _fake_ssh_client(commands)
    deployer._install_service()
    peer_cmds = [c for c in commands if f"disable --now {PEER_SERVICE_NAME}" in c]
    assert peer_cmds, "安装步骤应包含 disable --now 对端服务"
    assert "|| true" in peer_cmds[0], "对端未安装时不得阻塞部署"
    assert all(s["ok"] for s in deployer.steps)


def test_systemctl_cmd():
    cmd = _systemctl_cmd("start")
    assert "XDG_RUNTIME_DIR=/run/user/$(id -u)" in cmd
    assert f"systemctl --user start {SERVICE_NAME}" in cmd


def test_deployer_defaults():
    d = EaiBoxDeployer("10.0.0.1", "lscatfish", "secret")
    assert d.remote_dir == "/home/lscatfish/MyProj/bridge_dist"
    assert d.ip == "10.0.0.1"


def test_deployer_remote_dir_override():
    d = EaiBoxDeployer("10.0.0.1", "u", "p", remote_dir="/opt/bridge")
    assert d.remote_dir == "/opt/bridge"


def test_local_dist_exists():
    # bridge_dist 必须在 PC 上存在，否则部署无文件可传
    assert LOCAL_DIST.exists()
    assert (LOCAL_DIST / "eai_bridge.py").exists()
    assert (LOCAL_DIST / "setup.sh").exists()


def test_skip_names_excludes_generated():
    # venv/logs/.env/pid 不应被传输；.env 现在作为配置源需要传输
    assert "venv" in _SKIP_NAMES
    assert "logs" in _SKIP_NAMES
    assert ".env" not in _SKIP_NAMES


def test_transfer_normalizes_crlf_and_skips_pycache(monkeypatch, tmp_path):
    """SFTP 传输时把 CRLF 转成 LF，并跳过 .pyc / __pycache__。"""
    from unittest.mock import MagicMock

    from embodied_agent.gui.ops.eai_deploy import EaiBoxDeployer

    # 使用临时 bridge_dist，避免污染真实目录
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.LOCAL_DIST", tmp_path)

    # 构造本地文件
    (tmp_path / "setup.sh").write_bytes(b"#!/bin/bash\r\nset -e\r\n")
    (tmp_path / ".env").write_bytes(b"A=1\r\nB=2\r\n")
    (tmp_path / "start.sh").write_bytes(b"#!/bin/bash\n")
    (tmp_path / "foo.pyc").write_bytes(b"bad")
    (tmp_path / "__pycache__").mkdir()

    sftp = MagicMock()
    client = MagicMock()
    client.open_sftp.return_value = sftp

    putfo_calls = []
    put_calls = []
    chmod_calls = []

    def fake_putfo(fl, remote_path):
        putfo_calls.append((remote_path, fl.read()))

    def fake_put(local_path, remote_path):
        put_calls.append((local_path, remote_path))

    def fake_chmod(remote_path, mode):
        chmod_calls.append((remote_path, mode))

    sftp.putfo = fake_putfo
    sftp.put = fake_put
    sftp.chmod = fake_chmod

    deployer = EaiBoxDeployer("10.0.0.1", "u", "p")
    deployer._client = client
    deployer._transfer()

    # setup.sh / .env 含 CRLF，应走 putfo 并转成 LF
    setup_putfo = [c for c in putfo_calls if c[0].endswith("setup.sh")]
    env_putfo = [c for c in putfo_calls if c[0].endswith(".env")]
    assert setup_putfo, "setup.sh 应使用 putfo 写入"
    assert setup_putfo[0][1] == b"#!/bin/bash\nset -e\n"
    assert env_putfo, ".env 应使用 putfo 写入"
    assert b"\r" not in env_putfo[0][1]

    # start.sh 原本就是 LF，可走 put
    assert any("start.sh" in c[0] for c in put_calls)

    # 每个传输的文件都 chmod 保留权限
    assert len(chmod_calls) == 3

    # .pyc 与 __pycache__ 未被传输
    all_remote_paths = [c[0] for c in putfo_calls + put_calls]
    assert not any("foo.pyc" in p for p in all_remote_paths)
    assert not any("__pycache__" in p for p in all_remote_paths)


def test_port_open_closed_port():
    from embodied_agent.gui.ops.eai_deploy import _port_open

    assert _port_open(1) is False  # 端口 1 几乎必然未开


def test_pc_proxy_command_uses_correct_entrypoint(monkeypatch):
    """自动启动 PC 代理时必须使用 proxy.py 包的正确入口命令 `proxy`，而非 `proxy.py`。"""
    from embodied_agent.gui.ops.eai_deploy import PC_PROXY_PORT, _ensure_pc_proxy

    class FakeProc:
        def __init__(self, cmd):
            self.cmd = cmd
            self.returncode = None

        def poll(self):
            return None

        def communicate(self, timeout=None):
            return b"", b""

        def terminate(self):
            pass

        def wait(self, timeout=None):
            pass

    calls = []

    def fake_port_open(port, host="127.0.0.1"):
        calls.append((port, host))
        # 第一次检查端口未占用，第二次（启动后）已占用
        return len(calls) > 1

    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy._port_open", fake_port_open)
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy._find_uv", lambda: "uv")
    monkeypatch.setattr("time.sleep", lambda _x: None)

    captured = {}

    def fake_popen(cmd, **_kwargs):
        captured["cmd"] = cmd
        return FakeProc(cmd)

    monkeypatch.setattr("subprocess.Popen", fake_popen)

    proc, ok, msg = _ensure_pc_proxy(PC_PROXY_PORT)
    assert ok is True
    assert captured["cmd"] == [
        "uv",
        "run",
        "--with",
        "proxy.py",
        "proxy",
        "--hostname",
        "0.0.0.0",
        "--port",
        str(PC_PROXY_PORT),
    ]
    assert captured["cmd"].count("proxy.py") == 1  # 只作为包名，不作为可执行文件名
    assert proc is not None


def test_pc_proxy_port_constant():
    from embodied_agent.gui.ops.eai_deploy import PC_PROXY_PORT

    assert PC_PROXY_PORT == 18080


class _FakeClient:
    """占位，避免后续如需 import 时不为空。"""

    pass


# remote_deploy.py 相关测试已迁移到 integration 目录，本文件保持单元测试。


def test_spawn_with_file_log_no_pipe(tmp_path):
    """子进程输出重定向到文件（回归：PIPE 不消费会把子进程 stderr 写阻塞，冻结事件循环）。"""
    log_path = tmp_path / "out" / "console.log"
    proc = _spawn_with_file_log([sys.executable, "-c", "print('hello-pipe-test')"], log_path)
    proc.wait(timeout=10)
    proc.console_log_file.close()
    assert "hello-pipe-test" in log_path.read_text(encoding="utf-8")
    # 附带诊断句柄
    assert proc.console_log_path == log_path
    # 明确不走 PIPE（PIPE 才是阻塞源）
    assert proc.stdout is None


def test_tail_file(tmp_path):
    f = tmp_path / "x.log"
    f.write_text("a" * 1000, encoding="utf-8")
    tail = _tail_file(f, limit=100)
    assert tail == "a" * 100
    assert _tail_file(None) == ""
    assert _tail_file(tmp_path / "missing.log") == ""
