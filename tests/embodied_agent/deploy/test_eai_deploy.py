# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX 一键部署模块测试（单元，不连真实盒子）。"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

from embodied_agent.gui.ops.eai_deploy import (
    LOCAL_DIST,
    PEER_SERVICE_NAME,
    SERVICE_NAME,
    SKIP_NAMES,
    UNIT_TEMPLATE,
    EaiBoxDeployer,
    spawn_with_file_log,
    tail_file,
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
    deployer = EaiBoxDeployer("10.0.0.1", "u", "p", ssh_client=_fake_ssh_client(commands))
    deployer.install_service()
    peer_cmds = [c for c in commands if f"disable --now {PEER_SERVICE_NAME}" in c]
    assert peer_cmds, "安装步骤应包含 disable --now 对端服务"
    assert "|| true" in peer_cmds[0], "对端未安装时不得阻塞部署"
    assert all(s["ok"] for s in deployer.steps)


def _root_linger_ssh(linger_out: bytes, linger_status: int, verify_out: bytes) -> MagicMock:
    """root 登录（id -u=0）假 SSH：enable-linger / show-user 输出与退出码可控，其余命令恒成功。"""

    def exec_command(cmd, timeout=None):
        stdout, stderr = MagicMock(), MagicMock()
        stderr.read.return_value = b""
        if "id -u" in cmd:
            stdout.read.return_value = b"0"
            status = 0
        elif "SSH_CONNECTION" in cmd:
            # _prepare_pc_proxy 经 SSH 读盒子视角的 PC IP，fake 走 ssh_client= 公开注入缝应答
            stdout.read.return_value = b"10.0.0.2\n"
            status = 0
        elif "enable-linger" in cmd:
            stdout.read.return_value = linger_out
            status = linger_status
        elif "show-user" in cmd:
            stdout.read.return_value = verify_out
            status = 0
        else:
            stdout.read.return_value = b""
            status = 0
        stdout.channel.recv_exit_status.return_value = status
        return MagicMock(), stdout, stderr

    client = MagicMock()
    client.exec_command = exec_command
    client.open_sftp.return_value = MagicMock()
    return client


def _deploy_with_root_linger(monkeypatch, tmp_path, linger_out: bytes, linger_status: int, verify_out: bytes) -> dict:
    """空包目录 + PC 代理公开缝打桩后跑完整 deploy，linger 由 fake SSH 控制。

    PC 代理打桩走模块级公开函数 `ensure_pc_proxy`（I/O 边界），不替换部署器私有
    方法（tests/AGENTS.md 核心纪律 2）；`_prepare_pc_proxy` 真实逻辑经 ssh_client=
    注入缝的 fake SSH 应答驱动（SSH_CONNECTION 分支回 PC IP）。
    """

    def fake_ensure_pc_proxy():
        return None, True, "已运行（测试桩）"

    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.LOCAL_DIST", tmp_path)
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.ensure_pc_proxy", fake_ensure_pc_proxy)
    client = _root_linger_ssh(linger_out, linger_status, verify_out)
    return EaiBoxDeployer("10.0.0.1", "root", "p", ssh_client=client).deploy()


def _linger_step(result: dict) -> dict:
    return next(s for s in result["steps"] if "enable-linger" in s["name"])


def _deploy_with_sudo_linger(monkeypatch, tmp_path, commands: list[str], stdin_writes: list) -> dict:
    """普通账号（id -u=1000）假 SSH：记录命令串与 stdin 写入，linger 验证恒 yes。"""

    def fake_ensure_pc_proxy():
        return None, True, "已运行（测试桩）"

    def exec_command(cmd, timeout=None):
        commands.append(cmd)
        stdout, stderr = MagicMock(), MagicMock()
        stderr.read.return_value = b""
        if "id -u" in cmd:
            stdout.read.return_value = b"1000"
        elif "SSH_CONNECTION" in cmd:
            # _prepare_pc_proxy 经 SSH 读盒子视角的 PC IP，fake 走 ssh_client= 公开注入缝应答
            stdout.read.return_value = b"10.0.0.2\n"
        elif "show-user" in cmd:
            stdout.read.return_value = b"yes"
        else:
            stdout.read.return_value = b""
        stdout.channel.recv_exit_status.return_value = 0
        stdin = MagicMock()
        stdin.write.side_effect = lambda data: stdin_writes.append((cmd, data))
        return stdin, stdout, stderr

    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.LOCAL_DIST", tmp_path)
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.ensure_pc_proxy", fake_ensure_pc_proxy)
    client = MagicMock()
    client.exec_command = exec_command
    client.open_sftp.return_value = MagicMock()
    return EaiBoxDeployer("10.0.0.1", "u", "p", ssh_client=client).deploy()


def test_deploy_sudo_linger_password_via_stdin_not_command(monkeypatch, tmp_path):
    """issue #1072/#1294：普通账号 sudo 密码经 stdin 通道写入，命令串不得内插密码。

    密码含 shell 元字符（本用例密码 "p" 仅示意）内插命令串会破坏命令语义导致
    linger 静默失效；修复后命令串恒为 `sudo -S loginctl enable-linger <user>`。
    """
    commands: list[str] = []
    stdin_writes: list[tuple[str, bytes]] = []
    result = _deploy_with_sudo_linger(monkeypatch, tmp_path, commands, stdin_writes)

    assert result["ok"] is True
    linger_cmds = [c for c in commands if "enable-linger" in c]
    assert linger_cmds == ["sudo -S loginctl enable-linger u 2>&1"], linger_cmds
    assert stdin_writes == [("sudo -S loginctl enable-linger u 2>&1", b"p\n")], stdin_writes
    assert _linger_step(result)["ok"] is True


def test_deploy_root_linger_failure_keeps_real_error(monkeypatch, tmp_path):
    """issue #1164：root 主路径 linger 失败时步骤 output 须保留 enable-linger 真实报错，不得只剩验证值 no。"""
    result = _deploy_with_root_linger(monkeypatch, tmp_path, b"Failed to enable linger: ...\n", 1, b"no")
    linger = _linger_step(result)
    assert linger["ok"] is False
    assert result["ok"] is False
    assert "Failed to enable linger" in linger["output"]
    assert "no" in linger["output"]


def test_deploy_root_linger_success_output_yes(monkeypatch, tmp_path):
    """root 主路径 linger 成功：output 即验证值 yes（root 分支此前全仓零测试）。"""
    result = _deploy_with_root_linger(monkeypatch, tmp_path, b"", 0, b"yes")
    linger = _linger_step(result)
    assert result["ok"] is True
    assert linger["ok"] is True
    assert linger["output"] == "yes"


def test_deploy_full_flow_step_sequence(monkeypatch, tmp_path):
    """issue #1074 骨架收敛回归：bridge 步骤序列与完成文案逐位锁死，
    基类可选钩子（模型同步/健康验证）不得给 bridge 流程加步骤；
    首位「PC 代理」是骨架固定步骤（#1842 起真实 _prepare_pc_proxy 进入本锁）。"""
    result = _deploy_with_root_linger(monkeypatch, tmp_path, b"", 0, b"yes")
    assert result["ok"] is True
    assert result["msg"] == "部署完成，服务已启动"
    names = [s["name"] for s in result["steps"]]
    assert names == [
        "PC 代理(:18080)",
        "创建目录",
        "传输文件",
        "安装依赖(setup.sh)",
        "同步 .env（含 PC IP）",
        "写 systemd unit",
        "daemon-reload",
        "停用对端语音服务(互斥)",
        "enable",
        "restart(启动)",
        "enable-linger(持久化)",
    ]


def test_systemctl_cmd():
    cmd = EaiBoxDeployer("10.0.0.1", "u", "p").systemctl_cmd("start")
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
    assert "venv" in SKIP_NAMES
    assert "logs" in SKIP_NAMES
    assert ".env" not in SKIP_NAMES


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

    deployer = EaiBoxDeployer("10.0.0.1", "u", "p", ssh_client=client)
    deployer.transfer()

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
    from embodied_agent.gui.ops.eai_deploy import port_open

    assert port_open(1) is False  # 端口 1 几乎必然未开


def test_pc_proxy_command_uses_correct_entrypoint(monkeypatch):
    """自动启动 PC 代理时必须使用 proxy.py 包的正确入口命令 `proxy`，而非 `proxy.py`。"""
    from embodied_agent.gui.ops.eai_deploy import PC_PROXY_PORT, ensure_pc_proxy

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

    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.port_open", fake_port_open)
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.find_uv", lambda: "uv")
    monkeypatch.setattr("time.sleep", lambda _x: None)

    captured = {}

    def fake_popen(cmd, **_kwargs):
        captured["cmd"] = cmd
        return FakeProc(cmd)

    monkeypatch.setattr("subprocess.Popen", fake_popen)

    proc, ok, msg = ensure_pc_proxy(PC_PROXY_PORT)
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


def test_pc_proxy_console_log_uses_console_prefix_and_repo_root(monkeypatch):
    """proxy 取证文件必须命中 issue #124 的 console_ 排除前缀、且落在 REPO_ROOT/data/logs。

    回归（issue #1069）：旧名 proxy_console_*.log 不匹配 log_reader._source_files 的
    排除名单（speech_/eai_box_/console_），会被 agent 源 glob 拾取，把 uv/pip 原始行
    混进 Web 日志流——与 issue #124 修掉的 speech_console_* 是同一类问题换前缀复发。
    """
    from embodied_agent.gui.ops.eai_deploy import PC_PROXY_PORT, REPO_ROOT, ensure_pc_proxy

    calls: list[int] = []

    def fake_port_open(port, host="127.0.0.1"):
        calls.append(1)
        return len(calls) > 1  # 第一次未监听（走拉起路径），启动后已监听

    captured = {}

    def fake_spawn(cmd, log_path, cwd=None):
        captured["log_path"] = log_path
        return MagicMock()

    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.port_open", fake_port_open)
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.find_uv", lambda: "uv")
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.spawn_with_file_log", fake_spawn)
    monkeypatch.setattr("time.sleep", lambda _x: None)

    ensure_pc_proxy(PC_PROXY_PORT)
    log_path = captured["log_path"]
    assert log_path.name.startswith("console_proxy_"), log_path.name
    assert not log_path.name.startswith("proxy_console_"), log_path.name
    # 绝对路径且与 speech 服务同目录（service.py 的 console_speech_ 先例），不依赖 cwd
    assert log_path.parent == REPO_ROOT / "data" / "logs"


def test_pc_proxy_port_constant():
    from embodied_agent.gui.ops.eai_deploy import PC_PROXY_PORT

    assert PC_PROXY_PORT == 18080


def test_spawn_with_file_log_no_pipe(tmp_path):
    """子进程输出重定向到文件（回归：PIPE 不消费会把子进程 stderr 写阻塞，冻结事件循环）。"""
    log_path = tmp_path / "out" / "console.log"
    proc = spawn_with_file_log([sys.executable, "-c", "print('hello-pipe-test')"], log_path)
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
    tail = tail_file(f, limit=100)
    assert tail == "a" * 100
    assert tail_file(None) == ""
    assert tail_file(tmp_path / "missing.log") == ""
