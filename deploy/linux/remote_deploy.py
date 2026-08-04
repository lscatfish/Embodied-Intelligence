#!/usr/bin/env python3
"""One-click remote deployment of the EAI_BOX packages over SSH.

Runs on the LOCAL PC. Two deployment targets (--package):
- bridge（默认）: deploy/linux/bridge_dist（音频桥，PC 端推理时盒子跑它）；
- speech: deploy/linux/speech_dist（盒子端推理包：完整语音服务 + 模型增量同步）。

对 speech 目标额外：SHA-256 manifest 增量传输模型（首次全量约 1GB，之后只传变化文件），
部署完成后从盒子侧 curl /health 验证。

No IPs or usernames are hardcoded — pass the remote as user@host.
The PC's own IP is auto-detected on the remote side from SSH_CONNECTION.

Usage:
    python deploy/linux/remote_deploy.py user@192.168.x.x deploy [--package bridge|speech] [--force-models]
    python deploy/linux/remote_deploy.py user@192.168.x.x status [--package ...]
    python deploy/linux/remote_deploy.py user@192.168.x.x logs [--package ...]
    python deploy/linux/remote_deploy.py user@192.168.x.x restart [--package ...]
    python deploy/linux/remote_deploy.py user@192.168.x.x stop [--package ...]
    python deploy/linux/remote_deploy.py user@192.168.x.x uninstall [--package ...]

Options:
    --remote-dir PATH   Remote install dir (default: ~/MyProj/<package>_dist)
    --proxy PORT        Start pip downloads through local proxy on this port
                        (default: no proxy; use when the remote has no internet)
    --no-start          Do not start the service after deploy
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[2]

PACKAGE_INFO = {
    "bridge": {
        "local_dist": REPO_ROOT / "deploy" / "linux" / "bridge_dist",
        "service": "eai-bridge.service",
        "description": "EAI_BOX Audio Bridge",
        "entry": "eai_bridge.py",
        "unit": """[Unit]
Description=EAI_BOX Audio Bridge
After=network.target

[Service]
Type=simple
WorkingDirectory={remote_dir}
ExecStart={remote_dir}/venv/bin/python {remote_dir}/eai_bridge.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
""",
    },
    "speech": {
        "local_dist": REPO_ROOT / "deploy" / "linux" / "speech_dist",
        "service": "eai-speech.service",
        "description": "EAI_BOX Speech Service (box-side inference)",
        "entry": "box_service.py",
        "unit": """[Unit]
Description=EAI_BOX Speech Service (box-side inference)
After=network.target

[Service]
Type=simple
WorkingDirectory={remote_dir}
ExecStart={remote_dir}/venv/bin/python {remote_dir}/box_service.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
""",
    },
}

MODEL_MANIFEST = "model_manifest.json"


def run(cmd: list[str], *, tty: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    printable = " ".join(cmd)
    print(f"$ {printable}")
    return subprocess.run(cmd, check=check)


def ssh(target: str, remote_cmd: str, *, tty: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["ssh"]
    if tty:
        cmd.append("-t")
    cmd += [target, remote_cmd]
    return run(cmd, tty=tty, check=check)


def systemctl_user(target: str, action: str) -> subprocess.CompletedProcess:
    return ssh(target, f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action}")


# ─── speech 目标：模型清单与增量同步 ───

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _model_sources() -> list[tuple[Path, str]]:
    """枚举本地模型文件 → (本地路径, 盒子端相对路径)，只收录存在的文件。"""
    sources: list[tuple[Path, str]] = []
    models = REPO_ROOT / "speech_models"

    def add_dir(local_dir: Path, remote_rel: str) -> None:
        if not local_dir.is_dir():
            return
        for p in sorted(local_dir.rglob("*")):
            if p.is_file() and p.name != ".gitattributes":
                sources.append((p, f"{remote_rel}/{p.relative_to(local_dir).as_posix()}"))

    def add_file(local: Path, remote_rel: str) -> None:
        if local.is_file():
            sources.append((local, remote_rel))

    add_dir(models / "asr", "asr")
    add_file(models / "speech_resources" / "silero_vad.onnx", "speech_resources/silero_vad.onnx")
    add_file(models / "speech_resources" / "wakeup_xiaoyitx.table", "speech_resources/wakeup_xiaoyitx.table")
    add_dir(models / "tts" / "zh", "tts/zh")
    add_dir(
        REPO_ROOT / "kws" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
        "kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
    )
    add_file(REPO_ROOT / "kws" / "keywords_xiaoju.txt", "kws/keywords_xiaoju.txt")
    add_dir(REPO_ROOT / "assets" / "speech", "speech")
    return sources


def _remote_manifest(target: str, models_dir: str) -> dict[str, str]:
    """读取远端 manifest；不存在/损坏返回空（触发全量）。"""
    proc = ssh(
        target,
        f"cat {models_dir}/{MODEL_MANIFEST} 2>/dev/null",
        check=False,
    )
    try:
        data = json.loads(proc.stdout or "{}")
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, ValueError):
        return {}


def _write_remote_manifest(target: str, models_dir: str, manifest: dict[str, str]) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, sort_keys=True)
        tmp = Path(f.name)
    try:
        run(["scp", str(tmp), f"{target}:{models_dir}/{MODEL_MANIFEST}"])
    finally:
        tmp.unlink(missing_ok=True)


def sync_models_cli(target: str, home: str, force: bool = False) -> dict:
    """通过 ssh + scp 增量同步模型（sha256 manifest），返回 {total, uploaded, skipped}。"""
    models_dir = f"{home}/MyProj/speech_models"
    ssh(target, f"mkdir -p {models_dir}")
    sources = _model_sources()
    local = {PurePosixPath(rel).as_posix(): _sha256(p) for p, rel in sources}
    if force:
        targets = sorted(local)
    else:
        remote = _remote_manifest(target, models_dir)
        targets = sorted(p for p in local if p not in remote or remote[p] != local[p])

    rel_to_local = {PurePosixPath(rel).as_posix(): p for p, rel in sources}
    if targets:
        # 确保远端目录存在（收集所有父目录一次性 mkdir）
        dirs = sorted({str(PurePosixPath(t).parent) for t in targets})
        ssh(target, "mkdir -p " + " ".join(f"{models_dir}/{d}" for d in dirs))
        for rel in targets:
            run(["scp", str(rel_to_local[rel]), f"{target}:{models_dir}/{rel}"])
    _write_remote_manifest(target, models_dir, local)
    return {"total": len(local), "uploaded": len(targets), "skipped": len(local) - len(targets)}


def deploy(args: argparse.Namespace) -> None:
    info = PACKAGE_INFO[args.package]
    remote_dir = args.remote_dir
    home = remote_dir.rsplit("/", 1)[0]

    print(f"== 1/7 传输 {args.package}_dist ==")
    ssh(args.target, f"mkdir -p {home}")
    run(["scp", "-r", str(info["local_dist"]), f"{args.target}:{home}/"])

    if args.package == "speech":
        print("== 2/7 同步模型（增量，首次全量约 1GB） ==")
        report = sync_models_cli(args.target, home, force=args.force_models)
        print(f"模型 {report['total']} 个文件，本次上传 {report['uploaded']}，跳过 {report['skipped']}")
        step_index = 3
    else:
        step_index = 2

    print(f"== {step_index}/7 创建 venv 并安装依赖 ==")
    proxy_env = ""
    if args.proxy:
        proxy_env = f"PROXY=http://$(echo $SSH_CONNECTION | awk '{{print $1}}'):{args.proxy} "
    ssh(
        args.target,
        f"cd {remote_dir} && {proxy_env}bash setup.sh",
        tty=True,
    )

    print(f"== {step_index + 1}/7 同步 .env（PC 侧配置 + 注入当前 PC IP） ==")
    ssh(
        args.target,
        f"cd {remote_dir} && "
        "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
        "sed -i \"s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/\" .env && "
        "grep -E 'HOST|PORT|ENGINE|PROVIDER' .env",
    )

    print(f"== {step_index + 2}/7 安装 systemd 用户服务 ==")
    unit = info["unit"].format(remote_dir=remote_dir)
    ssh(
        args.target,
        "mkdir -p ~/.config/systemd/user && "
        f"cat > ~/.config/systemd/user/{info['service']} <<'EOF'\n{unit}EOF\n",
    )
    systemctl_user(target=args.target, action="daemon-reload")
    systemctl_user(target=args.target, action=f"enable {info['service']}")

    print(f"== {step_index + 3}/7 允许用户服务未登录存活（linger，需要 sudo 密码） ==")
    ssh(args.target, "sudo loginctl enable-linger $USER", tty=True, check=False)

    if not args.no_start:
        print(f"== {step_index + 4}/7 启动服务并验证 ==")
        systemctl_user(target=args.target, action=f"restart {info['service']}")
        if args.package == "speech":
            ssh(
                args.target,
                "for i in $(seq 1 12); do "
                "curl -sf http://127.0.0.1:8765/health && break; sleep 2.5; done",
                check=False,
            )
        status(args)
    else:
        print(f"== {step_index + 4}/7 完成（未启动，--no-start） ==")


def status(args: argparse.Namespace) -> None:
    service = PACKAGE_INFO[args.package]["service"]
    ssh(
        args.target,
        "XDG_RUNTIME_DIR=/run/user/$(id -u) "
        f"systemctl --user status {service} --no-pager",
        check=False,
    )


def logs(args: argparse.Namespace) -> None:
    service = PACKAGE_INFO[args.package]["service"]
    ssh(
        args.target,
        "XDG_RUNTIME_DIR=/run/user/$(id -u) "
        f"journalctl --user -u {service} -n 50 --no-pager",
        check=False,
    )


def uninstall(args: argparse.Namespace) -> None:
    service = PACKAGE_INFO[args.package]["service"]
    print("== 停止并禁用服务 ==")
    systemctl_user(target=args.target, action=f"stop {service}")
    systemctl_user(target=args.target, action=f"disable {service}")

    print("== 删除 systemd 单元 ==")
    ssh(args.target, f"rm -f ~/.config/systemd/user/{service}")
    systemctl_user(target=args.target, action="daemon-reload")

    print("== 删除安装目录 ==")
    ssh(args.target, f"rm -rf {args.remote_dir}")

    print("完成。系统包（python3.10-venv/libportaudio2/alsa-utils）未卸载，")
    print("如需清理：sudo apt-get remove python3.10-venv libportaudio2 alsa-utils")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="远程 EAI_BOX，格式 user@host")
    parser.add_argument(
        "action",
        choices=["deploy", "status", "logs", "start", "stop", "restart", "uninstall"],
        help="执行的操作",
    )
    parser.add_argument("--package", choices=["bridge", "speech"], default="bridge", help="部署目标（默认 bridge）")
    parser.add_argument("--force-models", action="store_true", help="speech 目标：强制全量重传模型")
    parser.add_argument("--remote-dir", default=None, help="远程安装目录（默认 ~/MyProj/<package>_dist）")
    parser.add_argument("--proxy", type=int, default=0, help="本地代理端口（远程无外部网络时使用）")
    parser.add_argument("--no-start", action="store_true", help="deploy 后不启动服务")
    args = parser.parse_args()

    if args.remote_dir is None:
        args.remote_dir = f"~/MyProj/{args.package}_dist"
    # ~ 在远端 shell 中展开，这里只校验格式
    if not args.remote_dir.startswith(("~/", "/")):
        parser.error("--remote-dir 必须以 ~/ 或 / 开头")

    actions = {
        "deploy": deploy,
        "status": status,
        "logs": logs,
        "start": lambda a: systemctl_user(a.target, f"start {PACKAGE_INFO[a.package]['service']}"),
        "stop": lambda a: systemctl_user(a.target, f"stop {PACKAGE_INFO[a.package]['service']}"),
        "restart": lambda a: systemctl_user(a.target, f"restart {PACKAGE_INFO[a.package]['service']}"),
        "uninstall": uninstall,
    }
    try:
        actions[args.action](args)
    except subprocess.CalledProcessError as exc:
        print(f"命令失败（退出码 {exc.returncode}）", file=sys.stderr)
        sys.exit(exc.returncode)


if __name__ == "__main__":
    main()
