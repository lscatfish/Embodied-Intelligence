# SPDX-License-Identifier: Apache-2.0
"""盒子端推理包（speech_dist）部署器测试（单元，不连真实盒子）。"""

from __future__ import annotations

from unittest.mock import MagicMock

from embodied_agent.gui.ops.speech.box_deploy import (
    PEER_SERVICE_NAME,
    SERVICE_NAME,
    UNIT_TEMPLATE,
    SpeechBoxDeployer,
)
from embodied_agent.speech.client.health_probe import SpeechHealth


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


def test_unit_template_conflicts_peer():
    """issue #237：speech 与 bridge 两语音服务互斥，unit 声明 Conflicts 防手动 start 并存。"""
    assert f"Conflicts={PEER_SERVICE_NAME}" in UNIT_TEMPLATE
    assert PEER_SERVICE_NAME == "eai-bridge.service"
    assert SERVICE_NAME == "eai-speech.service"


def test_install_service_disables_peer():
    """issue #237：部署 speech 包时停用对端 bridge 服务（对端未安装也不阻塞部署）。"""
    commands: list[str] = []
    deployer = SpeechBoxDeployer("10.0.0.1", "u", "p", ssh_client=_fake_ssh_client(commands))
    deployer.install_service()
    peer_cmds = [c for c in commands if f"disable --now {PEER_SERVICE_NAME}" in c]
    assert peer_cmds, "安装步骤应包含 disable --now 对端服务"
    assert "|| true" in peer_cmds[0], "对端未安装时不得阻塞部署"
    assert all(s["ok"] for s in deployer.steps)


def test_deploy_root_linger_failure_keeps_real_error(monkeypatch):
    """issue #1164：root 主路径 linger 失败时步骤 output 须保留 enable-linger 真实报错，不得只剩验证值 no。"""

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
            stdout.read.return_value = b"Failed to enable linger: ...\n"
            status = 1
        elif "show-user" in cmd:
            stdout.read.return_value = b"no"
            status = 0
        else:
            stdout.read.return_value = b""
            status = 0
        stdout.channel.recv_exit_status.return_value = status
        return MagicMock(), stdout, stderr

    def fake_ensure_pc_proxy():
        return None, True, "已运行（测试桩）"

    # PC 代理/健康验证打桩走模块级公开函数（I/O 边界），不替换部署器私有方法
    # （tests/AGENTS.md 核心纪律 2）；_prepare_pc_proxy/_verify_health 真实逻辑进覆盖
    monkeypatch.setattr("embodied_agent.gui.ops.eai_deploy.ensure_pc_proxy", fake_ensure_pc_proxy)
    # 健康验证需真实 HTTP 轮询盒子，本测试焦点在 linger 输出，不在就绪断言
    monkeypatch.setattr(
        "embodied_agent.gui.ops.speech.box_deploy.probe_speech_health_sync",
        lambda *args, **kwargs: SpeechHealth(reachable=True, ready=True, msg="就绪（测试桩）"),
    )
    monkeypatch.setattr("embodied_agent.gui.ops.speech.box_deploy.build_model_sources", lambda: [])

    client = MagicMock()
    client.exec_command = exec_command
    client.open_sftp.return_value = MagicMock()
    result = SpeechBoxDeployer("10.0.0.1", "root", "p", ssh_client=client).deploy()

    linger = next(s for s in result["steps"] if "enable-linger" in s["name"])
    assert linger["ok"] is False
    assert result["ok"] is False
    assert "Failed to enable linger" in linger["output"]
    assert "no" in linger["output"]
