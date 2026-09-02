# SPDX-License-Identifier: Apache-2.0
"""盒子端推理部署测试：模型 manifest 增量同步 + speech_dist 部署器（fake paramiko）。

先例：tests/gui/test_routes.py 的 _fake_paramiko 手法；纯函数先例 test_speech_env.py。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from embodied_agent.gui.ops.model_sync import (
    EXPECTED_ASR_DECODER_SHA256,
    MANIFEST_NAME,
    ModelSyncError,
    SftpSyncBackend,
    build_manifest,
    diff_manifests,
    sync_models,
)
from embodied_agent.gui.ops.speech import box_deploy as speech_box_deploy
from embodied_agent.gui.ops.speech import box_env as speech_box_env
from embodied_agent.gui.ops.speech.box_deploy import SpeechBoxDeployer

# ─── fake sftp（内存文件系统，manifest 写入可持久） ───


class _ReadFile:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _WriteFile:
    def __init__(self, sftp, path: str) -> None:
        self._sftp = sftp
        self._path = path
        self._buf = b""

    def write(self, data) -> None:
        self._buf += data if isinstance(data, bytes) else data.encode()

    def close(self) -> None:
        self._sftp.files[self._path] = self._buf

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class FakeSftp:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.mkdirs: list[str] = []

    def close(self) -> None:
        pass

    def chmod(self, path: str, mode: int) -> None:
        pass

    def putfo(self, src, dest: str) -> None:
        data = src.read()
        if not isinstance(data, bytes):
            data = data.encode()
        self.files[dest] = data

    def open(self, path: str, mode: str = "r"):
        if "w" in mode or "a" in mode:
            return _WriteFile(self, path)
        return _ReadFile(self.files.get(path, b"{}"))

    def mkdir(self, path: str) -> None:
        self.mkdirs.append(path)

    def put(self, local: str, remote: str) -> None:
        self.puts.append(remote)
        self.files[remote] = Path(local).read_bytes()


# ─── model_sync 纯函数 ───


class TestModelManifest:
    def test_rejects_known_bad_asr_decoder_before_deploy(self, tmp_path):
        decoder = tmp_path / "speech_models" / "asr" / "decoder.int8.onnx"
        decoder.parent.mkdir(parents=True)
        decoder.write_bytes(b"known-bad-decoder")
        sftp = FakeSftp()

        with pytest.raises(ModelSyncError, match="decoder.int8.onnx"):
            sync_models(SftpSyncBackend(sftp), [(decoder, "asr/decoder.int8.onnx")], "/home/u/speech_models")

        assert sftp.puts == []

    def test_expected_decoder_hash_matches_verified_upstream_model(self):
        assert EXPECTED_ASR_DECODER_SHA256 == "4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771"

    def test_build_manifest_and_diff(self, tmp_path):
        a = tmp_path / "a.txt"
        b = tmp_path / "b.txt"
        a.write_text("x")
        b.write_text("y")
        sources = [(a, "models/a.txt"), (b, "models/b.txt")]
        local = build_manifest(sources)
        assert set(local) == {"models/a.txt", "models/b.txt"}
        assert len(local["models/a.txt"]) == 64

        missing, changed = diff_manifests({"models/a.txt": local["models/a.txt"]}, local)
        assert missing == ["models/b.txt"]
        assert changed == []

        remote = {"models/a.txt": "0" * 64, "models/b.txt": local["models/b.txt"]}
        missing2, changed2 = diff_manifests(remote, local)
        assert missing2 == []
        assert changed2 == ["models/a.txt"]

    def test_sync_models_incremental_and_force(self, tmp_path):
        files = [tmp_path / f"m{i}.onnx" for i in range(3)]
        for i, f in enumerate(files):
            f.write_bytes(b"x" * (i + 1))
        sources = [(f, f"models/m{i}.onnx") for i, f in enumerate(files)]
        sftp = FakeSftp()
        remote_dir = "/home/u/speech_models"

        first = sync_models(SftpSyncBackend(sftp), sources, remote_dir)
        assert first["uploaded"] == 3
        assert len(sftp.puts) == 3

        second = sync_models(SftpSyncBackend(sftp), sources, remote_dir)
        assert second["uploaded"] == 0
        assert second["skipped"] == 3

        files[1].write_bytes(b"changed-content")
        third = sync_models(SftpSyncBackend(sftp), sources, remote_dir)
        assert third["uploaded"] == 1
        assert sftp.puts[-1].endswith("models/m1.onnx")

        force = sync_models(SftpSyncBackend(sftp), sources, remote_dir, force=True)
        assert force["uploaded"] == 3
        assert force["force"] is True

    def test_sync_models_upload_failure_raises_and_not_marked_synced(self, tmp_path):
        """上传失败必须上浮（禁止静默吞掉），且失败文件不得写入远端 manifest。"""
        files = [tmp_path / f"m{i}.onnx" for i in range(3)]
        for i, f in enumerate(files):
            f.write_bytes(b"x" * (i + 1))
        sources = [(f, f"models/m{i}.onnx") for i, f in enumerate(files)]

        class FailingSftp(FakeSftp):
            def put(self, local: str, remote: str) -> None:
                if remote.endswith("m1.onnx"):
                    raise OSError("disk full")
                super().put(local, remote)

        sftp = FailingSftp()
        remote_dir = "/home/u/speech_models"
        with pytest.raises(ModelSyncError, match="m1.onnx"):
            sync_models(SftpSyncBackend(sftp), sources, remote_dir)

        # 失败文件未被标记为已同步：下次增量同步仍会尝试它（直接读 fake 文件表里的 manifest；
        # manifest 可能因失败而从未写入，等价于空清单）
        manifest_bytes = sftp.files.get(f"{remote_dir}/{MANIFEST_NAME}")
        remote = json.loads(manifest_bytes) if manifest_bytes else {}
        assert "models/m1.onnx" not in remote

    def test_sync_models_manifest_write_failure_raises(self, tmp_path):
        f = tmp_path / "m.onnx"
        f.write_bytes(b"x")

        class NoWriteSftp(FakeSftp):
            def open(self, path: str, mode: str = "r"):
                if "w" in mode:
                    raise OSError("read-only fs")
                return super().open(path, mode)

        with pytest.raises(ModelSyncError, match="清单"):
            sync_models(SftpSyncBackend(NoWriteSftp()), [(f, "models/m.onnx")], "/home/u/speech_models")

    def test_build_model_sources_lists_existing_files(self):
        sources = speech_box_deploy.build_model_sources()
        assert sources
        for local, rel in sources:
            assert local.is_file()
            assert rel.startswith(("asr/", "speech_resources/", "tts/", "kws/", "speech/"))


# ─── speech_box_env ───


class TestSpeechBoxEnv:
    def test_update_and_read_env(self, tmp_path, monkeypatch):
        # frozen 实例不改字段，整体换成指向 tmp_path 的临时实例
        monkeypatch.setattr(
            speech_box_env,
            "SPEECH_BOX_ENV",
            replace(speech_box_env.SPEECH_BOX_ENV, env_path=tmp_path / "speech_dist" / ".env"),
        )
        speech_box_env.SPEECH_BOX_ENV.update(
            {"AUBO_SPEECH_PC_HTTP_PORT": "9000", "AUBO_SPEECH_WAKEUP_ENGINE": "kws", "BAD_KEY": "x"}
        )
        data = speech_box_env.SPEECH_BOX_ENV.read()
        assert data["AUBO_SPEECH_PC_HTTP_PORT"] == "9000"
        assert data["AUBO_SPEECH_WAKEUP_ENGINE"] == "kws"
        assert "BAD_KEY" not in data

    def test_update_rejects_non_int(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            speech_box_env,
            "SPEECH_BOX_ENV",
            replace(speech_box_env.SPEECH_BOX_ENV, env_path=tmp_path / "speech_dist" / ".env"),
        )
        with pytest.raises(ValueError):
            speech_box_env.SPEECH_BOX_ENV.update({"AUBO_SPEECH_ASR_NUM_THREADS": "abc"})


# ─── SpeechBoxDeployer 全流程 ───


def _fake_paramiko(monkeypatch):
    import paramiko

    def exec_command(cmd, timeout=60):
        stdout = MagicMock()
        if "id -u" in cmd:
            stdout.read.return_value = b"1000"
        elif "Linger" in cmd:
            stdout.read.return_value = b"yes\n"
        else:
            stdout.read.return_value = b""
        stdout.channel.recv_exit_status.return_value = 0
        stderr = MagicMock()
        stderr.read.return_value = b""
        # stdin 须为可写 stub：sudo 分支密码经 stdin 通道写入（#1072/#1294，
        # 对齐 test_eai_deploy.py::_fake_ssh_client 做法）
        return (MagicMock(), stdout, stderr)

    ssh = MagicMock()
    ssh.exec_command.side_effect = exec_command
    sftp = FakeSftp()
    ssh.open_sftp.return_value = sftp
    monkeypatch.setattr(paramiko, "SSHClient", MagicMock(return_value=ssh))
    return ssh, sftp


class TestSpeechBoxDeployer:
    def test_deploy_runs_full_flow(self, monkeypatch, tmp_path):
        ssh, sftp = _fake_paramiko(monkeypatch)

        fake_model = tmp_path / "tiny.onnx"
        fake_model.write_bytes(b"model")
        monkeypatch.setattr(
            speech_box_deploy,
            "build_model_sources",
            lambda: [(fake_model, "asr/tiny.onnx")],
        )

        def fake_prepare(self):
            self._pc_ip = "10.0.0.2"
            self._steps.append({"name": "PC 代理(:18080)", "ok": True, "output": "就绪（打桩）"})
            return True

        def fake_verify(self):
            self._steps.append({"name": "健康验证(/health)", "ok": True, "output": "已就绪"})

        monkeypatch.setattr(SpeechBoxDeployer, "_prepare_pc_proxy", fake_prepare)
        monkeypatch.setattr(SpeechBoxDeployer, "_verify_health", fake_verify)

        deployer = SpeechBoxDeployer("1.2.3.4", "u", "p")
        result = deployer.deploy()

        assert result["ok"] is True
        names = [s["name"] for s in result["steps"]]
        # .env 必须随代码传输（部署器随后在远端 patch PC IP），engines/ 子目录文件必须到位
        remote_files = list(sftp.files)
        assert any(k.endswith("/.env") for k in remote_files), remote_files
        assert any(k.endswith("/engines/base.py") for k in remote_files), remote_files
        cmds = [c.args[0] for c in ssh.exec_command.call_args_list]
        assert any("mkdir -p" in cmd and "/engines" in cmd for cmd in cmds), cmds
        # speech 含模型加载，setup.sh 安装窗口比 bridge 长（骨架差异点，不得漂移回 600）
        setup_calls = [c for c in ssh.exec_command.call_args_list if "setup.sh" in c.args[0]]
        assert setup_calls, cmds
        assert setup_calls[0].kwargs.get("timeout") == 900
        for expected in (
            "传输代码",
            "传输模型(增量同步)",
            "安装依赖(setup.sh)",
            "同步 .env（含 PC IP）",
            "写 systemd unit",
            "enable-linger(持久化)",
            "健康验证(/health)",
        ):
            assert any(expected in n for n in names), names

    def test_ssh_failure_returns_early(self, monkeypatch):
        import paramiko

        def fail_connect(**kwargs):
            raise ConnectionError("auth failed")

        ssh = MagicMock()
        ssh.connect.side_effect = fail_connect
        monkeypatch.setattr(paramiko, "SSHClient", MagicMock(return_value=ssh))
        deployer = SpeechBoxDeployer("1.2.3.4", "u", "p")
        result = deployer.deploy()
        assert result["ok"] is False
        assert "SSH 连接失败" in result["msg"]

    def test_model_upload_failure_marks_deploy_failed(self, monkeypatch, tmp_path):
        """模型上传失败 → 传输模型步骤失败、整体部署失败（不再静默报 ok）。"""
        ssh, sftp = _fake_paramiko(monkeypatch)

        def fail_put(local, remote):
            raise OSError("disk full")

        monkeypatch.setattr(sftp, "put", fail_put)

        fake_model = tmp_path / "tiny.onnx"
        fake_model.write_bytes(b"model")
        monkeypatch.setattr(
            speech_box_deploy,
            "build_model_sources",
            lambda: [(fake_model, "asr/tiny.onnx")],
        )

        def fake_prepare(self):
            self._pc_ip = "10.0.0.2"
            self._steps.append({"name": "PC 代理(:18080)", "ok": True, "output": "就绪（打桩）"})
            return True

        monkeypatch.setattr(SpeechBoxDeployer, "_prepare_pc_proxy", fake_prepare)
        # 健康验证不在本测试覆盖面内：真实轮询会向不可达 IP 发 12 次 httpx（本机 TUN 代理下每次 ~4.5s，
        # 单测实测 105s），同 test_deploy_runs_full_flow 打桩（此时盒子本就不可达，ok=False 忠实场景）
        monkeypatch.setattr(
            SpeechBoxDeployer,
            "_verify_health",
            lambda self: self._steps.append({"name": "健康验证(/health)", "ok": False, "output": "未就绪（打桩）"}),
        )

        deployer = SpeechBoxDeployer("1.2.3.4", "u", "p")
        result = deployer.deploy()

        assert result["ok"] is False
        model_steps = [s for s in result["steps"] if s["name"].startswith("传输模型")]
        assert model_steps and model_steps[0]["ok"] is False
        assert "tiny.onnx" in model_steps[0]["output"]
