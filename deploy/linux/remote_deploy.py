#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""One-click remote deployment of the EAI_BOX packages over SSH.

Runs on the LOCAL PC. Two deployment targets (--package):
- bridge（默认）: deploy/linux/bridge_dist（音频桥，PC 端推理时盒子跑它）；
- speech: deploy/linux/speech_dist（盒子端推理包：完整语音服务 + 模型增量同步）。

对 speech 目标额外：SHA-256 manifest 增量传输模型（首次全量约 1GB，之后只传变化文件），
部署完成后从 PC 侧请求盒子 /health 验证（probe_speech_health_sync，issue #410 单一来源）。

与 GUI 部署器（`_SshDeployerBase`，src/embodied_agent/gui/ops/eai_deploy.py）逻辑对齐
（issue #1294，对齐不并类——CLI 保留终端 ssh/scp + key 认证的独立入口）：
- 网络策略：盒子安装**一律强制走 PC 代理（proxy.py :18080）**，绝不直连盒子内部网络；
  未运行自动拉起，部署结束自动关掉本次拉起的代理进程；
- 部署本包即停用对端语音服务（互斥，issue #237）；
- 传输条目范围与 CRLF→LF 归一复用 eai_deploy（iter_dist_entries / normalize_crlf）；
- linger 执行后验证生效（终端交互 sudo 输密码，命令串不涉密码）。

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
    --no-start          Do not start the service after deploy
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# 复用 src 内 GUI 部署器的单一来源件（模型清单/systemd unit/条目枚举/归一/代理生命周期，
# 两端不漂移，issue #1294）；脚本直接以 `python deploy/linux/remote_deploy.py` 运行，
# 需把 src/ 加入 sys.path
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from embodied_agent.gui.ops.eai_deploy import (  # noqa: E402
    PC_PROXY_PORT,
    ensure_pc_proxy,
    iter_dist_entries,
    normalize_crlf,
    stop_proxy_proc,
)
from embodied_agent.gui.ops.eai_deploy import PEER_SERVICE_NAME as BRIDGE_PEER_SERVICE  # noqa: E402
from embodied_agent.gui.ops.eai_deploy import UNIT_TEMPLATE as BRIDGE_UNIT_TEMPLATE  # noqa: E402
from embodied_agent.gui.ops.model_sync import build_model_sources, sync_models  # noqa: E402
from embodied_agent.gui.ops.speech.box_deploy import PEER_SERVICE_NAME as SPEECH_PEER_SERVICE  # noqa: E402
from embodied_agent.gui.ops.speech.box_deploy import UNIT_TEMPLATE as SPEECH_UNIT_TEMPLATE  # noqa: E402
from embodied_agent.gui.ops.speech.box_deploy import render_health_step_output  # noqa: E402
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS  # noqa: E402
from embodied_agent.speech.client.health_probe import WORDING_LOCAL_SERVICE, probe_speech_health_sync  # noqa: E402

PACKAGE_INFO = {
    "bridge": {
        "local_dist": REPO_ROOT / "deploy" / "linux" / "bridge_dist",
        "service": "eai-bridge.service",
        "peer_service": BRIDGE_PEER_SERVICE,
        "description": "EAI_BOX Audio Bridge",
        "entry": "eai_bridge.py",
        "unit": BRIDGE_UNIT_TEMPLATE,
    },
    "speech": {
        "local_dist": REPO_ROOT / "deploy" / "linux" / "speech_dist",
        "service": "eai-speech.service",
        "peer_service": SPEECH_PEER_SERVICE,
        "description": "EAI_BOX Speech Service (box-side inference)",
        "entry": "box_service.py",
        "unit": SPEECH_UNIT_TEMPLATE,
    },
}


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


def ssh_capture(target: str, remote_cmd: str) -> subprocess.CompletedProcess:
    """执行远端命令并捕获 stdout（不打印、不 check，供调用方判定输出）。"""
    return subprocess.run(
        ["ssh", target, remote_cmd],
        capture_output=True,
        text=True,
        check=False,
    )


def systemctl_user(target: str, action: str) -> subprocess.CompletedProcess:
    return ssh(target, f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action}")


# ─── 模型同步：ssh/scp 传输后端（协议对齐 SftpSyncBackend，issue #1294）───


class ScpSyncBackend:
    """sync_models 的 CLI 传输后端：ssh + scp（复用终端 SSH key 认证）。

    duck-typed 协议对齐 `SftpSyncBackend`（src/embodied_agent/gui/ops/model_sync.py）：
    read_json / ensure_dir / upload / write_text；清单校验与 diff 决策在 sync_models
    编排层单源，本类只承载文件通道。
    """

    def __init__(self, target: str) -> None:
        self._target = target
        self._made_dirs: set[str] = set()

    def read_json(self, remote_path: str):
        proc = ssh_capture(self._target, f"cat {remote_path} 2>/dev/null")
        if proc.returncode != 0:
            raise FileNotFoundError(proc.stderr.strip() or remote_path)
        return json.loads(proc.stdout)

    def ensure_dir(self, remote_dir: str) -> None:
        # 同目录只建一次（模型按路径排序，同目录文件连续）
        if remote_dir in self._made_dirs:
            return
        ssh(self._target, f"mkdir -p {remote_dir}")
        self._made_dirs.add(remote_dir)

    def upload(self, local: str, remote: str) -> None:
        run(["scp", local, f"{self._target}:{remote}"])

    def write_text(self, remote_path: str, text: str) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write(text)
            tmp = Path(f.name)
        try:
            run(["scp", str(tmp), f"{self._target}:{remote_path}"])
        finally:
            tmp.unlink(missing_ok=True)


# ─── deploy 子命令任务对象（编排对齐 _SshDeployerBase，issue #1294）───


class DeployTask:
    """CLI deploy 任务：步骤序列、网络策略与 GUI 部署器一致，仅认证通道不同。

    软失败（linger 未生效 / 健康未就绪）不中断部署但计入 failures，最终退出码 1；
    硬失败（ssh/scp 非零退出）经 run(check=True) 抛 CalledProcessError 中止。
    """

    def __init__(self, args: argparse.Namespace) -> None:
        self.package = args.package
        self.info = PACKAGE_INFO[args.package]
        self.target = args.target
        self.remote_dir = args.remote_dir
        self.home = args.remote_dir.rsplit("/", 1)[0]
        self.no_start = args.no_start
        self.force_models = args.force_models
        self._pc_ip = ""
        self._proxy_proc: subprocess.Popen | None = None
        self.failures: list[str] = []

    def run(self) -> int:
        """执行全流程部署，返回进程退出码（0 成功，1 存在软失败）。"""
        try:
            self._step("探测 PC IP + 确保 PC 代理")(self._prepare_pc_proxy)
            self._step(f"传输 {self.package}_dist")(self._transfer)
            if self.package == "speech":
                self._step("同步模型（增量，首次全量约 1GB）")(self._sync_models)
            self._step("创建 venv 并安装依赖（经 PC 代理）")(self._setup_deps)
            self._step("同步 .env（PC 侧配置 + 注入当前 PC IP）")(self._write_env)
            self._step("安装 systemd 用户服务")(self._install_service)
            self._step("允许用户服务未登录存活（linger，需要 sudo 密码）")(self._enable_linger)
            self._start_and_verify()
        finally:
            # 只关本次拉起的代理；用户预先手动运行的代理不动（与 GUI 部署器一致）
            stop_proxy_proc(self._proxy_proc)
            self._proxy_proc = None
        if self.failures:
            print("部署完成但存在警告：")
            for f in self.failures:
                print(f"- {f}")
            return 1
        return 0

    @staticmethod
    def _step(title: str):
        """步骤标题打印器：`_step("标题")(fn)` 包裹一个无参步骤函数。"""

        def wrapper(fn):
            print(f"\n== {title} ==")
            fn()

        return wrapper

    def _prepare_pc_proxy(self) -> None:
        proc = ssh_capture(self.target, "echo $SSH_CONNECTION | awk '{print $1}'")
        pc_ip = proc.stdout.strip()
        if proc.returncode != 0 or not pc_ip:
            raise SystemExit("无法从 SSH_CONNECTION 获取 PC IP，中止部署")
        self._pc_ip = pc_ip
        proxy_proc, ok, diagnostic = ensure_pc_proxy()
        self._proxy_proc = proxy_proc
        if not ok:
            raise SystemExit(f"PC 代理未就绪，无法安装依赖（不使用盒子网络）：{diagnostic}")
        tag = "自动启动" if proxy_proc else "已运行"
        print(f"PC 代理(:{PC_PROXY_PORT}) 就绪（{tag}），box 经 http://{pc_ip}:{PC_PROXY_PORT} 下载")

    def _transfer(self) -> None:
        # 条目范围与 CRLF→LF 归一复用 GUI 部署器单一来源（eai_deploy）；
        # 归一后暂存到本地临时目录再整树 scp（scp -r 会带上目录结构）
        ssh(self.target, f"mkdir -p {self.home}")
        entries = iter_dist_entries(self.info["local_dist"])
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / self.info["local_dist"].name
            staged.mkdir()
            for local, rel in entries:
                dest = staged / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(normalize_crlf(local.read_bytes()))
                shutil.copymode(local, dest)
            run(["scp", "-r", str(staged), f"{self.target}:{self.home}/"])
        print(f"已传输 {len(entries)} 个条目: " + ", ".join(rel for _, rel in entries))

    def _sync_models(self) -> None:
        report = sync_models(
            ScpSyncBackend(self.target),
            build_model_sources(REPO_ROOT),
            f"{self.home}/speech_models",
            force=self.force_models,
        )
        print(f"模型 {report['total']} 个文件，本次上传 {report['uploaded']}，跳过 {report['skipped']}")

    def _setup_deps(self) -> None:
        ssh(
            self.target,
            f"cd {self.remote_dir} && PROXY=http://{self._pc_ip}:{PC_PROXY_PORT} bash setup.sh",
            tty=True,
        )

    def _write_env(self) -> None:
        ssh(
            self.target,
            f"cd {self.remote_dir} && "
            "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
            'sed -i "s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/" .env && '
            "grep -E 'HOST|PORT|ENGINE|PROVIDER' .env",
        )

    def _install_service(self) -> None:
        unit = self.info["unit"].format(remote_dir=self.remote_dir)
        ssh(
            self.target,
            f"mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/{self.info['service']} <<'EOF'\n{unit}EOF\n",
        )
        systemctl_user(target=self.target, action="daemon-reload")
        # 互斥（issue #237）：两语音服务抢同一麦克风/喇叭，部署本包即停用对端；
        # 对端未安装时命令失败属正常（|| true 兜住），不阻塞部署
        ssh(
            self.target,
            f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user disable --now {self.info['peer_service']} 2>&1 || true",
        )
        systemctl_user(target=self.target, action=f"enable {self.info['service']}")

    def _enable_linger(self) -> None:
        # 终端交互 sudo（-t 分配 tty，用户手输密码，命令串不涉密码）
        ssh(self.target, "sudo loginctl enable-linger $USER", tty=True, check=False)
        proc = ssh_capture(self.target, "loginctl show-user $USER --value -p Linger")
        if "yes" not in proc.stdout.lower():
            msg = f"linger 未生效（show-user: {proc.stdout.strip() or '(空)'}），SSH 断开后服务可能停止"
            self.failures.append(msg)
            print(f"[警告] {msg}")
        else:
            print("linger 已生效")

    def _start_and_verify(self) -> None:
        if self.no_start:
            print("\n== 完成（未启动，--no-start）==")
            return
        print("\n== 启动服务 ==")
        systemctl_user(target=self.target, action=f"restart {self.info['service']}")
        if self.package == "speech":
            print("\n== 健康验证(/health，PC 侧探测) ==")
            host = self.target.split("@")[-1]
            result = probe_speech_health_sync(
                DEFAULT_SPEECH_ENDPOINTS.box_url(host),
                timeout=2.5,
                retries=12,
                retry_interval_s=2.5,
                wording=WORDING_LOCAL_SERVICE,
            )
            print(render_health_step_output(result))
            if not result.ready:
                self.failures.append("盒子端推理服务未就绪（/health）")
        _print_status(self.target, self.info["service"])


def _print_status(target: str, service: str) -> None:
    ssh(
        target,
        f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user status {service} --no-pager",
        check=False,
    )


def status(args: argparse.Namespace) -> None:
    _print_status(args.target, PACKAGE_INFO[args.package]["service"])


def logs(args: argparse.Namespace) -> None:
    service = PACKAGE_INFO[args.package]["service"]
    ssh(
        args.target,
        f"XDG_RUNTIME_DIR=/run/user/$(id -u) journalctl --user -u {service} -n 50 --no-pager",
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
    parser.add_argument("--no-start", action="store_true", help="deploy 后不启动服务")
    args = parser.parse_args()

    if args.remote_dir is None:
        args.remote_dir = f"~/MyProj/{args.package}_dist"
    # ~ 在远端 shell 中展开，这里只校验格式
    if not args.remote_dir.startswith(("~/", "/")):
        parser.error("--remote-dir 必须以 ~/ 或 / 开头")

    def deploy(a: argparse.Namespace) -> None:
        sys.exit(DeployTask(a).run())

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
