"""Distributed 模式部署器（AiBoxDistDeployer）单元测试。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.gui.ops.ai_box_deploy import AiBoxDistDeployer


@pytest.fixture
def deployer():
    return AiBoxDistDeployer(
        ip="192.168.1.101",
        user="bst",
        password="test123",
        pc_host="192.168.1.100",
        pc_port=8766,
    )


class TestAiBoxDistDeployer:
    """AiBoxDistDeployer 核心逻辑测试。"""

    def test_init_defaults(self):
        d = AiBoxDistDeployer("10.0.0.1", "user", "pass")
        assert d.ip == "10.0.0.1"
        assert d.user == "user"
        assert d.password == "pass"
        assert d.remote_dir == "/home/user/ai_box_dist"
        assert d.pc_port == 8766
        assert d.model_paths == {}

    def test_init_custom_remote_dir(self):
        d = AiBoxDistDeployer("10.0.0.1", "user", "pass", remote_dir="/opt/box")
        assert d.remote_dir == "/opt/box"

    def test_init_model_paths(self):
        paths = {"asr_model_dir": "/data/models/asr", "tts_model_path": "/data/models/tts"}
        d = AiBoxDistDeployer("10.0.0.1", "user", "pass", model_paths=paths)
        assert d.model_paths == paths

    def test_deploy_ssh_failure(self, deployer):
        """SSH 连接失败时返回错误。"""
        with patch("paramiko.SSHClient") as mock_cls:
            mock_client = MagicMock()
            mock_client.connect.side_effect = Exception("Connection refused")
            mock_cls.return_value = mock_client

            result = deployer.deploy()
            assert result["ok"] is False
            assert "SSH 连接失败" in result["msg"]
            assert result["steps"] == []

    def test_deploy_success(self, deployer):
        """完整部署流程（mock SSH）。"""
        with patch("paramiko.SSHClient") as mock_cls:
            mock_client = MagicMock()
            mock_cls.return_value = mock_client

            # mock exec_command 返回成功
            def mock_exec(cmd, timeout=60):
                stdout = MagicMock()
                stderr = MagicMock()
                stdout.read.return_value = b"ok"
                stderr.read.return_value = b""
                stdout.channel.recv_exit_status.return_value = 0
                return None, stdout, stderr

            mock_client.exec_command.side_effect = mock_exec

            # mock SFTP
            mock_sftp = MagicMock()
            mock_client.open_sftp.return_value = mock_sftp

            # mock is-active 返回 active，linger 验证返回 yes
            def mock_exec_health(cmd, timeout=60):
                stdout = MagicMock()
                stderr = MagicMock()
                if "is-active" in cmd:
                    stdout.read.return_value = b"active"
                elif "show-user" in cmd and "Linger" in cmd:
                    stdout.read.return_value = b"yes"
                else:
                    stdout.read.return_value = b"ok"
                stderr.read.return_value = b""
                stdout.channel.recv_exit_status.return_value = 0
                return None, stdout, stderr

            mock_client.exec_command.side_effect = mock_exec_health

            result = deployer.deploy()
            assert result["ok"] is True
            assert "部署完成" in result["msg"]
            assert len(result["steps"]) > 0

            # 验证步骤包含关键环节
            step_names = [s["name"] for s in result["steps"]]
            assert "清理旧版本" in step_names
            assert "传输文件" in step_names
            assert "解压/创建 venv" in step_names
            assert "验证 piper-tts" in step_names
            assert "写入 .env 配置" in step_names
            assert "写 systemd unit" in step_names
            assert "健康检查" in step_names

    def test_write_env_with_model_paths(self):
        """模型路径写入 .env。"""
        d = AiBoxDistDeployer(
            "10.0.0.1",
            "user",
            "pass",
            pc_host="192.168.1.100",
            model_paths={"asr_model_dir": "/data/asr", "tts_model_path": "/data/tts"},
        )
        with patch("paramiko.SSHClient") as mock_cls:
            mock_client = MagicMock()
            mock_cls.return_value = mock_client

            written_cmds = []

            def mock_exec(cmd, timeout=60):
                written_cmds.append(cmd)
                stdout = MagicMock()
                stderr = MagicMock()
                stdout.read.return_value = b"ok"
                stderr.read.return_value = b""
                stdout.channel.recv_exit_status.return_value = 0
                return None, stdout, stderr

            mock_client.exec_command.side_effect = mock_exec
            mock_sftp = MagicMock()
            mock_client.open_sftp.return_value = mock_sftp

            d.deploy()

            # 找到写 .env 的命令
            env_cmd = [c for c in written_cmds if ".env" in c and "AI_BOX_" in c]
            assert len(env_cmd) > 0
            env_content = env_cmd[0]
            assert "AI_BOX_PC_HOST=192.168.1.100" in env_content
            assert "AI_BOX_PC_PORT=8766" in env_content
            assert "AI_BOX_ASR_MODEL_DIR=/data/asr" in env_content
            assert "AI_BOX_TTS_MODEL_PATH=/data/tts" in env_content

    def test_health_check_failure(self, deployer):
        """健康检查失败时部署标记为未完全成功。"""
        with patch("paramiko.SSHClient") as mock_cls:
            mock_client = MagicMock()
            mock_cls.return_value = mock_client

            def mock_exec(cmd, timeout=60):
                stdout = MagicMock()
                stderr = MagicMock()
                if "is-active" in cmd:
                    stdout.read.return_value = b"inactive"
                else:
                    stdout.read.return_value = b"ok"
                stderr.read.return_value = b""
                stdout.channel.recv_exit_status.return_value = 0
                return None, stdout, stderr

            mock_client.exec_command.side_effect = mock_exec
            mock_sftp = MagicMock()
            mock_client.open_sftp.return_value = mock_sftp

            result = deployer.deploy()
            assert result["ok"] is False
            assert "未完全成功" in result["msg"]
