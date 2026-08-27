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
