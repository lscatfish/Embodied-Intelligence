"""AI 盒子分布式模式一键部署：通过 paramiko（密码认证）传输 ai_box_dist + 预打包 venv + systemd 服务。

与 Bridge 模式部署器（eai_deploy.py）设计一致，但针对 Distributed 模式的特点：
- 部署包为 deploy/linux/ai_box_dist/（完整语音管线）
- 依赖通过预打包 venv_box.tar.gz 解决（盒子端 pip 不可用）
- 模型路径通过 .env 注入（利用 pydantic-settings 环境变量覆盖）
- systemd 服务名不同（ai-box-client.service）
"""

from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path

_log = logging.getLogger(__name__)

# ai_box_dist 在 PC 上的位置：项目根/deploy/linux/ai_box_dist
LOCAL_DIST = Path(__file__).resolve().parents[4] / "deploy" / "linux" / "ai_box_dist"

SERVICE_NAME = "ai-box-client.service"

UNIT_TEMPLATE = """[Unit]
Description=AI Box Distributed Client
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={remote_dir}
ExecStart={remote_dir}/venv_box/bin/python {remote_dir}/ai_box_client.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""

# 不传输的条目（本地生成 / 目录 / pid）
_SKIP_NAMES = {"venv", "venv_box", "logs", "__pycache__", "MODELS"}


def _systemctl_cmd(action: str) -> str:
    """构造 systemctl --user 命令（带 XDG_RUNTIME_DIR，非交互 SSH 下必需）。"""
    return f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action} {SERVICE_NAME}"


class AiBoxDistDeployer:
    """一键部署 ai_box_dist 到 AI 盒子并安装 systemd 用户服务。"""

    def __init__(
        self,
        ip: str,
        user: str,
        password: str,
        remote_dir: str | None = None,
        pc_host: str | None = None,
        pc_port: int = 8766,
        model_paths: dict[str, str] | None = None,
    ) -> None:
        self.ip = ip
        self.user = user
        self.password = password
        self.remote_dir = remote_dir or f"/home/{user}/ai_box_dist"
        self.pc_host = pc_host  # PC IP（盒子视角），None 则自动探测
        self.pc_port = pc_port
        self.model_paths = model_paths or {}  # 可选模型路径覆盖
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
            self._step("清理旧版本", f"rm -rf {self.remote_dir} && mkdir -p {self.remote_dir}")
            self._transfer()
            self._extract_venv()
            self._verify_piper()
            self._write_env()
            self._install_service()
            self._enable_linger()
            self._health_check()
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
        """传输 ai_box_dist 代码文件（不含 venv/MODELS，venv 单独传 tar.gz）。"""
        sftp = self._client.open_sftp()
        transferred: list[str] = []
        try:
            for p in LOCAL_DIST.iterdir():
                if not p.is_file():
                    continue
                if (
                    p.name in _SKIP_NAMES
                    or p.name.endswith(".pid")
                    or p.name.endswith(".pyc")
                    or p.name.endswith(".pyo")
                    or p.name.endswith(".tar.gz")
                    or "__pycache__" in p.name
                ):
                    continue
                remote_path = f"{self.remote_dir}/{p.name}"
                data = p.read_bytes()
                # Windows 工作区可能检出 CRLF，盒子 bash 只能识别 LF
                if b"\r\n" in data:
                    data = data.replace(b"\r\n", b"\n")
                    sftp.putfo(BytesIO(data), remote_path)
                else:
                    sftp.put(str(p), remote_path)
                # 保留本地权限（setup.sh/start.sh 需要可执行位）
                sftp.chmod(remote_path, p.stat().st_mode)
                transferred.append(p.name)

            # 传输预打包 venv（如果存在）
            venv_tar = LOCAL_DIST / "venv_box.tar.gz"
            if venv_tar.exists():
                remote_venv = f"{self.remote_dir}/venv_box.tar.gz"
                sftp.put(str(venv_tar), remote_venv)
                transferred.append(f"venv_box.tar.gz ({venv_tar.stat().st_size // 1024 // 1024}MB)")

            # 传输离线 wheel 目录（如果存在）
            wheels_dir = LOCAL_DIST.parent.parent.parent / "wheels_aarch64"
            if wheels_dir.exists() and wheels_dir.is_dir():
                remote_wheels = f"{self.remote_dir}/wheels"
                # 先创建远程 wheels 目录
                self._run(f"mkdir -p {remote_wheels}", timeout=10)
                wheel_count = 0
                for whl in wheels_dir.iterdir():
                    if whl.suffix == ".whl":
                        sftp.put(str(whl), f"{remote_wheels}/{whl.name}")
                        wheel_count += 1
                transferred.append(f"wheels/ ({wheel_count} 个 wheel)")

            self._steps.append(
                {"name": "传输文件", "ok": True, "output": f"{len(transferred)} 个: " + ", ".join(transferred)}
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": "传输文件", "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _extract_venv(self) -> None:
        """解压预打包 venv；若无 tar.gz 则使用离线 wheel 在盒子端创建 venv_box。"""
        cmd = (
            f"cd {self.remote_dir} && "
            "if [ -f venv_box.tar.gz ]; then "
            "  tar xzf venv_box.tar.gz && rm venv_box.tar.gz && echo 'venv_box 解压完成'; "
            "elif [ -d venv_box ]; then "
            "  echo 'venv_box 已存在，跳过'; "
            "elif [ -d wheels ]; then "
            "  echo '使用离线 wheel 创建 venv_box...'; "
            "  python3 -m venv venv_box && "
            "  ./venv_box/bin/pip install --upgrade pip --no-index --find-links wheels -q && "
            "  ./venv_box/bin/pip install -r requirements.txt --no-index --find-links wheels -q && "
            "  echo 'venv_box 离线创建完成'; "
            "else "
            "  echo '错误: 无 venv_box.tar.gz、无 venv_box 目录、无 wheels 目录' >&2; exit 1; "
            "fi"
        )
        self._step("解压/创建 venv", cmd, timeout=300)

    def _verify_piper(self) -> None:
        """验证 piper-tts 在盒子端可用（防止部署后 TTS 静默失败）。"""
        cmd = (
            f"cd {self.remote_dir} && "
            "./venv_box/bin/python -c \"import piper; print('piper-tts OK')\" 2>&1"
        )
        self._step("验证 piper-tts", cmd, timeout=30)

    def _write_env(self) -> None:
        """生成 .env 配置（PC IP + 端口 + 可选模型路径）。"""
        # 自动探测 PC IP（盒子视角）
        pc_ip = self.pc_host
        if pc_ip is None:
            ok, out = self._run("echo $SSH_CONNECTION | awk '{print $1}'", timeout=5)
            pc_ip = out.strip() if ok else "192.168.1.100"

        env_lines = [
            "# AI 盒子分布式客户端配置（由 PC 部署时生成）",
            f"AI_BOX_PC_HOST={pc_ip}",
            f"AI_BOX_PC_PORT={self.pc_port}",
        ]
        # 可选模型路径覆盖
        for key, value in self.model_paths.items():
            env_lines.append(f"AI_BOX_{key.upper()}={value}")

        env_content = "\n".join(env_lines) + "\n"
        cmd = f"cat > {self.remote_dir}/.env <<'ENVEOF'\n{env_content}ENVEOF"
        self._step("写入 .env 配置", cmd)

    def _install_service(self) -> None:
        unit = UNIT_TEMPLATE.format(remote_dir=self.remote_dir)
        write_cmd = (
            f"mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/{SERVICE_NAME} <<'UNITEOF'\n{unit}UNITEOF"
        )
        self._step("写 systemd unit", write_cmd)
        self._step("daemon-reload", "XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user daemon-reload")
        self._step("enable", _systemctl_cmd("enable"))
        self._step("restart(启动)", _systemctl_cmd("restart"))

    def _enable_linger(self) -> None:
        """开启 linger，使服务在 SSH 会话结束后仍运行。root 免 sudo，否则 sudo -S。"""
        ok_uid, uid = self._run("id -u", timeout=5)
        if ok_uid and uid.strip() == "0":
            ok, out = self._run(f"loginctl enable-linger {self.user} 2>&1", timeout=15)
        else:
            ok, out = self._run(f"echo {self.password} | sudo -S loginctl enable-linger {self.user} 2>&1", timeout=15)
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

    def _health_check(self) -> None:
        """健康检查：确认服务正在运行。"""
        import time

        time.sleep(2)  # 等服务启动
        ok, out = self._run(_systemctl_cmd("is-active"), timeout=10)
        running = out.strip() == "active"
        self._steps.append(
            {
                "name": "健康检查",
                "ok": running,
                "output": f"服务状态: {out.strip()}" if running else f"服务未运行: {out.strip()}",
            }
        )
