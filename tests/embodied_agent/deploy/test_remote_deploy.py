# SPDX-License-Identifier: Apache-2.0
"""CLI 一键部署（deploy/linux/remote_deploy.py）单测：对齐 _SshDeployerBase 的关键行为（issue #1294）。

不连真实盒子：模块级子进程出口（run/ssh/ssh_capture）、PC 代理拉起与健康探测全部打桩，
锁命令序列（强制代理 / 互斥停对端 / linger 验证）、传输暂存 CRLF→LF 归一与条目过滤、
代理生命周期、模型同步后端、软失败退出码。
remote_deploy.py 不在 src 包内，按文件路径 importlib 加载（先例 test_bridge_dist_log_sink.py）。
"""

from __future__ import annotations

import importlib.util
import subprocess
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

_REMOTE_DEPLOY_PATH = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "remote_deploy.py"


def _load_remote_deploy():
    spec = importlib.util.spec_from_file_location("remote_deploy_cli", _REMOTE_DEPLOY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rd = _load_remote_deploy()


def _deploy_args(**overrides) -> Namespace:
    base = {
        "package": "bridge",
        "target": "user@192.168.1.50",
        "remote_dir": "~/MyProj/bridge_dist",
        "no_start": False,
        "force_models": False,
    }
    base.update(overrides)
    return Namespace(**base)


def _fake_dist(tmp_path: Path, name: str) -> Path:
    """临时部署包：含 CRLF 脚本与应被过滤的条目（__pycache__ / .pyc）。"""
    dist = tmp_path / name
    dist.mkdir()
    (dist / "setup.sh").write_bytes(b"#!/bin/bash\r\nset -e\r\n")
    (dist / ".env").write_bytes(b"A=1\r\n")
    (dist / "start.sh").write_bytes(b"#!/bin/bash\n")
    (dist / "foo.pyc").write_bytes(b"x")
    (dist / "__pycache__").mkdir()
    return dist


class _Recorder:
    """打桩记录子进程出口（run/ssh/ssh_capture）+ 代理生命周期；scp -r 时快照暂存目录内容。"""

    def __init__(self, monkeypatch, *, linger: str = "yes\n") -> None:
        self.ssh_cmds: list[str] = []
        self.run_cmds: list[list[str]] = []
        self.captured: list[str] = []
        self.staged_files: dict[str, bytes] = {}
        self.spawned_proxy = object()  # ensure_pc_proxy 返回的进程哨兵
        self.stopped: list[object] = []
        monkeypatch.setattr(rd, "ssh", self._ssh)
        monkeypatch.setattr(rd, "run", self._run)
        monkeypatch.setattr(rd, "ssh_capture", self._ssh_capture)
        monkeypatch.setattr(rd, "ensure_pc_proxy", lambda: (self.spawned_proxy, True, "就绪（打桩）"))
        monkeypatch.setattr(rd, "stop_proxy_proc", self.stopped.append)
        self._linger = linger

    def _ssh(self, target: str, remote_cmd: str, *, tty: bool = False, check: bool = True):
        self.ssh_cmds.append(remote_cmd)
        return subprocess.CompletedProcess([], 0)

    def _run(self, cmd: list[str], *, tty: bool = False, check: bool = True):
        self.run_cmds.append(cmd)
        if cmd[:2] == ["scp", "-r"]:
            staged = Path(cmd[2])
            self.staged_files = {
                p.relative_to(staged).as_posix(): p.read_bytes() for p in staged.rglob("*") if p.is_file()
            }
        return subprocess.CompletedProcess(cmd, 0)

    def _ssh_capture(self, target: str, remote_cmd: str):
        self.captured.append(remote_cmd)
        if "SSH_CONNECTION" in remote_cmd:
            stdout = "10.0.0.2"
        elif "Linger" in remote_cmd:
            stdout = self._linger
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout)


def test_deploy_bridge_forces_proxy_mutex_linger_and_normalizes_transfer(monkeypatch, tmp_path):
    """CLI deploy 对齐基类（#1294）：setup 强制注入 PC 代理、停用对端服务（#237）、
    linger 执行后验证、部署结束关掉本次拉起的代理；传输暂存做 CRLF→LF 与条目过滤。"""
    monkeypatch.setitem(rd.PACKAGE_INFO["bridge"], "local_dist", _fake_dist(tmp_path, "bridge_dist"))
    rec = _Recorder(monkeypatch)

    assert rd.DeployTask(_deploy_args()).run() == 0

    # setup.sh 强制注入代理地址（一律走 PC 代理，无直连路径）
    setup = [c for c in rec.ssh_cmds if "setup.sh" in c]
    assert setup and "PROXY=http://10.0.0.2:18080" in setup[0]

    # 互斥（#237）：停用对端 speech 服务；对端未安装不得阻塞（|| true）
    mutex = [c for c in rec.ssh_cmds if "disable --now eai-speech.service" in c]
    assert mutex and "|| true" in mutex[0]

    # linger：交互 sudo 后验证生效
    assert any("sudo loginctl enable-linger" in c for c in rec.ssh_cmds)
    assert any("show-user" in c and "Linger" in c for c in rec.captured)

    # 代理生命周期：本次拉起的进程在部署结束被关掉（用户手动起的代理不受影响）
    assert rec.stopped == [rec.spawned_proxy]

    # 暂存传输：CRLF→LF 归一 + 条目过滤（__pycache__ / .pyc 不上传）
    assert rec.staged_files["setup.sh"] == b"#!/bin/bash\nset -e\n"
    assert rec.staged_files[".env"] == b"A=1\n"
    assert rec.staged_files["start.sh"] == b"#!/bin/bash\n"
    assert "foo.pyc" not in rec.staged_files
    assert not any("__pycache__" in k for k in rec.staged_files)


def test_deploy_speech_syncs_models_and_probes_health_from_pc(monkeypatch, tmp_path):
    """speech 目标：模型同步走 ssh/scp 后端 + 单层 MyProj 模型目录（修复旧双层拼接），
    健康验证从 PC 侧探测盒子 URL（单一来源 probe_speech_health_sync，#410）。"""
    monkeypatch.setitem(rd.PACKAGE_INFO["speech"], "local_dist", _fake_dist(tmp_path, "speech_dist"))
    _Recorder(monkeypatch)
    monkeypatch.setattr(rd, "build_model_sources", lambda root: [])
    sync_calls: dict = {}

    def fake_sync(backend, sources, remote_dir, *, force=False):
        sync_calls.update(backend=backend, remote_dir=remote_dir, force=force)
        return {"total": 1, "uploaded": 1, "skipped": 0}

    probe_calls: dict = {}

    def fake_probe(url, *, timeout, retries, retry_interval_s, wording):
        probe_calls["url"] = url
        return SimpleNamespace(ready=True, error=None, status_code=200, checks={})

    monkeypatch.setattr(rd, "sync_models", fake_sync)
    monkeypatch.setattr(rd, "probe_speech_health_sync", fake_probe)

    assert rd.DeployTask(_deploy_args(package="speech", remote_dir="~/MyProj/speech_dist")).run() == 0

    assert isinstance(sync_calls["backend"], rd.ScpSyncBackend)
    assert sync_calls["remote_dir"] == "~/MyProj/speech_models"
    assert probe_calls["url"] == "http://192.168.1.50:8765"


def test_deploy_linger_not_effective_is_soft_failure(monkeypatch, tmp_path):
    """linger 验证不通过：部署不中断但退出码 1（软失败），代理仍在 finally 被关。"""
    monkeypatch.setitem(rd.PACKAGE_INFO["bridge"], "local_dist", _fake_dist(tmp_path, "bridge_dist"))
    rec = _Recorder(monkeypatch, linger="no\n")

    assert rd.DeployTask(_deploy_args()).run() == 1
    assert rec.stopped == [rec.spawned_proxy]


def test_scp_sync_backend_read_json_dir_dedup_and_upload(monkeypatch):
    """ScpSyncBackend 协议：read_json 走捕获输出的 ssh cat、同目录 mkdir 去重、scp 上传。"""
    backend = rd.ScpSyncBackend("user@host")
    ssh_cmds: list[str] = []
    run_cmds: list[list[str]] = []
    monkeypatch.setattr(rd, "ssh", lambda t, c, **k: ssh_cmds.append(c) or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(rd, "run", lambda cmd, **k: run_cmds.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    monkeypatch.setattr(rd, "ssh_capture", lambda t, c: subprocess.CompletedProcess([], 0, stdout='{"k": "v"}'))

    assert backend.read_json("/m/model_manifest.json") == {"k": "v"}
    backend.ensure_dir("/m/asr")
    backend.ensure_dir("/m/asr")  # 同目录去重（模型按路径排序，同目录文件连续）
    assert ssh_cmds == ["mkdir -p /m/asr"]

    backend.upload("local.bin", "/m/asr/x.bin")
    assert run_cmds[-1] == ["scp", "local.bin", "user@host:/m/asr/x.bin"]

    backend.write_text("/m/model_manifest.json", "{}")
    assert any(c[0] == "scp" and c[-1].endswith("model_manifest.json") for c in run_cmds)
