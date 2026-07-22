#!/usr/bin/env python3
"""One-click remote deployment of the EAI_BOX audio bridge over SSH.

Runs on the LOCAL PC. Transfers deploy/linux/bridge_dist to the remote
EAI_BOX, creates the venv (pip through a local proxy if requested), writes
.env, installs a systemd user service, and manages its lifecycle.

No IPs or usernames are hardcoded — pass the remote as user@host.
The PC's own IP is auto-detected on the remote side from SSH_CONNECTION.

Usage:
    python deploy/linux/remote_deploy.py user@192.168.x.x deploy
    python deploy/linux/remote_deploy.py user@192.168.x.x status
    python deploy/linux/remote_deploy.py user@192.168.x.x logs
    python deploy/linux/remote_deploy.py user@192.168.x.x restart
    python deploy/linux/remote_deploy.py user@192.168.x.x stop
    python deploy/linux/remote_deploy.py user@192.168.x.x uninstall

Options:
    --remote-dir PATH   Remote install dir (default: ~/MyProj/bridge_dist)
    --proxy PORT        Start pip downloads through local proxy on this port
                        (default: no proxy; use when the remote has no internet)
    --no-start          Do not start the service after deploy

Prerequisites on the remote (one-time, needs sudo):
    sudo apt-get install python3.10-venv libportaudio2 alsa-utils

Note: ssh/scp must be available locally. Password prompts are interactive;
for unattended runs set up key auth first (ssh-copy-id user@host).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

LOCAL_DIST = Path(__file__).resolve().parent / "bridge_dist"
SERVICE_NAME = "eai-bridge.service"

UNIT_TEMPLATE = """[Unit]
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
"""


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
    cmd = (
        "XDG_RUNTIME_DIR=/run/user/$(id -u) "
        f"systemctl --user {action}"
    )
    return ssh(target, cmd)


def deploy(args: argparse.Namespace) -> None:
    remote_dir = args.remote_dir
    home = remote_dir.rsplit("/", 1)[0]

    print("== 1/6 传输 bridge_dist ==")
    ssh(args.target, f"mkdir -p {home}")
    run(["scp", "-r", str(LOCAL_DIST), f"{args.target}:{home}/"])

    print("== 2/6 创建 venv 并安装依赖 ==")
    proxy_env = ""
    if args.proxy:
        # setup.sh 会从 SSH_CONNECTION 自动探测本机 IP 并使用该端口做代理
        proxy_env = f"PROXY=http://$(echo $SSH_CONNECTION | awk '{{print $1}}'):{args.proxy} "
    ssh(
        args.target,
        f"cd {remote_dir} && {proxy_env}bash setup.sh",
        tty=True,
    )

    print("== 3/6 写入 .env（PC IP 从 SSH_CONNECTION 自动探测） ==")
    ssh(
        args.target,
        f"cd {remote_dir} && "
        "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
        "sed -e \"s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/\" "
        ".env.example > .env && grep -E 'HOST|PORT' .env",
    )

    print("== 4/6 安装 systemd 用户服务 ==")
    unit = UNIT_TEMPLATE.format(remote_dir=remote_dir)
    ssh(
        args.target,
        "mkdir -p ~/.config/systemd/user && "
        f"cat > ~/.config/systemd/user/{SERVICE_NAME} <<'EOF'\n{unit}EOF\n",
    )
    systemctl_user(target=args.target, action="daemon-reload")
    systemctl_user(target=args.target, action=f"enable {SERVICE_NAME}")

    print("== 5/6 允许用户服务未登录存活（linger，需要 sudo 密码） ==")
    ssh(args.target, "sudo loginctl enable-linger $USER", tty=True, check=False)

    if not args.no_start:
        print("== 6/6 启动服务 ==")
        systemctl_user(target=args.target, action=f"restart {SERVICE_NAME}")
        status(args)
    else:
        print("== 6/6 完成（未启动，--no-start） ==")


def status(args: argparse.Namespace) -> None:
    # systemctl status 对 inactive 服务返回 3，属正常输出
    ssh(
        args.target,
        "XDG_RUNTIME_DIR=/run/user/$(id -u) "
        f"systemctl --user status {SERVICE_NAME} --no-pager",
        check=False,
    )


def logs(args: argparse.Namespace) -> None:
    ssh(
        args.target,
        "XDG_RUNTIME_DIR=/run/user/$(id -u) "
        f"journalctl --user -u {SERVICE_NAME} -n 50 --no-pager",
        check=False,
    )


def uninstall(args: argparse.Namespace) -> None:
    print("== 停止并禁用服务 ==")
    systemctl_user(target=args.target, action=f"stop {SERVICE_NAME}")
    systemctl_user(target=args.target, action=f"disable {SERVICE_NAME}")

    print("== 删除 systemd 单元 ==")
    ssh(args.target, f"rm -f ~/.config/systemd/user/{SERVICE_NAME}")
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
    parser.add_argument("--remote-dir", default="~/MyProj/bridge_dist", help="远程安装目录")
    parser.add_argument("--proxy", type=int, default=0, help="本地代理端口（远程无外部网络时使用）")
    parser.add_argument("--no-start", action="store_true", help="deploy 后不启动服务")
    args = parser.parse_args()

    # ~ 在远端 shell 中展开，这里只校验格式
    if not args.remote_dir.startswith(("~/", "/")):
        parser.error("--remote-dir 必须以 ~/ 或 / 开头")

    actions = {
        "deploy": deploy,
        "status": status,
        "logs": logs,
        "start": lambda a: systemctl_user(a.target, f"start {SERVICE_NAME}"),
        "stop": lambda a: systemctl_user(a.target, f"stop {SERVICE_NAME}"),
        "restart": lambda a: systemctl_user(a.target, f"restart {SERVICE_NAME}"),
        "uninstall": uninstall,
    }
    try:
        actions[args.action](args)
    except subprocess.CalledProcessError as exc:
        print(f"命令失败（退出码 {exc.returncode}）", file=sys.stderr)
        sys.exit(exc.returncode)


if __name__ == "__main__":
    main()
