"""EAI_BOX 一键部署：通过 paramiko（密码认证）传输 bridge_dist + setup + systemd 服务。

替代旧版 nohup 启动，统一用 systemd 用户服务（崩溃重启 Restart=always、linger 持久化）。
逻辑等价于 deploy/linux/remote_deploy.py，但改用 paramiko（密码认证）以便从 Web GUI 触发。
"""

from __future__ import annotations

import logging
from pathlib import Path

_log = logging.getLogger(__name__)

# bridge_dist 在 PC 上的位置：项目根/deploy/linux/bridge_dist
LOCAL_DIST = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "bridge_dist"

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

# 不传输的条目（本地生成 / 目录 / pid）
_SKIP_NAMES = {"venv", ".env", "logs", "__pycache__"}


def _systemctl_cmd(action: str) -> str:
    """构造 systemctl --user 命令（带 XDG_RUNTIME_DIR，非交互 SSH 下必需）。"""
    return f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action} {SERVICE_NAME}"


class EaiBoxDeployer:
    """一键部署 bridge_dist 到 EAI_BOX 并安装 systemd 用户服务。"""

    def __init__(self, ip: str, user: str, password: str, remote_dir: str | None = None) -> None:
        self.ip = ip
        self.user = user
        self.password = password
        self.remote_dir = remote_dir or f"/home/{user}/MyProj/bridge_dist"
        self._client = None
        self._steps: list[dict] = []

    def deploy(self) -> dict:
        """执行全流程部署，返回 {ok, msg, steps}。阻塞，需在线程中调用。"""
        import paramiko

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                self.ip,
                username=self.user,
                password=self.password,
                timeout=10,
                allow_agent=False,
                look_for_keys=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"SSH 连接失败: {exc}", "steps": []}
        self._client = client
        try:
            self._step("创建目录", f"mkdir -p {self.remote_dir}")
            self._transfer()
            self._step("安装依赖(setup.sh)", f"cd {self.remote_dir} && bash setup.sh", timeout=300)
            self._write_env()
            self._install_service()
            self._enable_linger()
            ok = all(s["ok"] for s in self._steps)
            msg = "部署完成，服务已启动" if ok else "部署未完全成功，见步骤详情"
            return {"ok": ok, "msg": msg, "steps": self._steps}
        finally:
            client.close()

    # ─── 步骤 ───

    def _run(self, cmd: str, timeout: float = 60.0) -> tuple[bool, str]:
        _, stdout, stderr = self._client.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        status = stdout.channel.recv_exit_status()
        return status == 0, (out + err).strip()

    def _step(self, name: str, cmd: str, timeout: float = 60.0) -> None:
        ok, out = self._run(cmd, timeout=timeout)
        self._steps.append({"name": name, "ok": ok, "output": out[-2000:]})
        if not ok:
            _log.warning("deploy step %s failed: %s", name, out[-500:])

    def _transfer(self) -> None:
        sftp = self._client.open_sftp()
        transferred: list[str] = []
        try:
            for p in LOCAL_DIST.iterdir():
                if not p.is_file() or p.name in _SKIP_NAMES or p.name.endswith(".pid"):
                    continue
                sftp.put(str(p), f"{self.remote_dir}/{p.name}")
                transferred.append(p.name)
            self._steps.append(
                {"name": "传输文件", "ok": True, "output": f"{len(transferred)} 个: " + ", ".join(transferred)}
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": "传输文件", "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _write_env(self) -> None:
        # 从 .env.example 生成 .env，BRIDGE_TARGET_HOST 设为 SSH_CONNECTION 的客户端 IP（PC）
        cmd = (
            f"cd {self.remote_dir} && "
            "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
            "sed -e \"s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/\" "
            ".env.example > .env && grep -E 'HOST|PORT' .env"
        )
        self._step("写 .env", cmd)

    def _install_service(self) -> None:
        unit = UNIT_TEMPLATE.format(remote_dir=self.remote_dir)
        write_cmd = (
            "mkdir -p ~/.config/systemd/user && "
            f"cat > ~/.config/systemd/user/{SERVICE_NAME} <<'UNITEOF'\n{unit}UNITEOF"
        )
        self._step("写 systemd unit", write_cmd)
        self._step("daemon-reload", _systemctl_cmd("daemon-reload"))
        self._step("enable", _systemctl_cmd("enable"))
        self._step("restart(启动)", _systemctl_cmd("restart"))

    def _enable_linger(self) -> None:
        """开启 linger，使服务在 SSH 会话结束后仍运行。root 免 sudo，否则 sudo -S。"""
        ok_uid, uid = self._run("id -u", timeout=5)
        if ok_uid and uid.strip() == "0":
            ok, out = self._run(f"loginctl enable-linger {self.user} 2>&1", timeout=15)
        else:
            # sudo -S 从 stdin 读密码；输出不含密码本身
            ok, out = self._run(
                f"echo {self.password} | sudo -S loginctl enable-linger {self.user} 2>&1", timeout=15
            )
        # 验证 linger 是否生效
        ok_v, verify = self._run(f"loginctl show-user {self.user} --value -p Linger 2>&1", timeout=10)
        lingering = ok_v and "yes" in verify.lower()
        self._steps.append(
            {
                "name": "enable-linger(持久化)",
                "ok": lingering,
                "output": (verify or out)[-500:],
            }
        )
        if not lingering:
            _log.warning("linger 未生效，服务可能在 SSH 断开后停止：%s", verify)
