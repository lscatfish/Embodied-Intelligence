"""盒子端推理服务（speech_dist）一键部署：paramiko（密码认证）传输代码与模型 + systemd。

与 EaiBoxDeployer（bridge_dist）同构：PC 代理（proxy.py :18080）装依赖、systemd 用户服务、
linger 持久化、逐步进度；差异点：
- 传输目标为 speech_dist（盒子端完整语音服务）；
- 额外增量传输模型（SHA-256 manifest，见 gui/ops/model_sync.py），首次全量约 1GB；
- systemd 服务名 eai-speech.service；
- 部署完成后从 PC 请求盒子 /health 验证。

网络策略与 bridge 一致：盒子安装默认走 PC 代理，绝不直接使用盒子网络。
"""

from __future__ import annotations

import logging
import time
from io import BytesIO
from pathlib import Path

import httpx

from embodied_agent.gui.ops.eai_deploy import _ensure_pc_proxy
from embodied_agent.gui.ops.model_sync import sync_models

_log = logging.getLogger(__name__)

# speech_dist 在 PC 上的位置：项目根/deploy/linux/speech_dist
LOCAL_SPEECH_DIST = Path(__file__).resolve().parents[4] / "deploy" / "linux" / "speech_dist"
REPO_ROOT = Path(__file__).resolve().parents[4]

SERVICE_NAME = "eai-speech.service"
PC_PROXY_PORT = 18080
REMOTE_MODELS_DIR = "MyProj/speech_models"

UNIT_TEMPLATE = """[Unit]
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
"""

_SKIP_NAMES = {"venv", "logs", "__pycache__"}


def build_model_sources(repo_root: Path = REPO_ROOT) -> list[tuple[Path, str]]:
    """枚举本地模型文件 → (本地路径, 盒子端相对路径)。

    模型布局见 deploy/linux/speech_dist/README.md；只收录存在的文件。
    """
    sources: list[tuple[Path, str]] = []
    models = repo_root / "speech_models"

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
        repo_root / "kws" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
        "kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
    )
    add_file(repo_root / "kws" / "keywords_xiaoju.txt", "kws/keywords_xiaoju.txt")
    add_dir(repo_root / "assets" / "speech", "speech")
    return sources


class SpeechBoxDeployer:
    """一键部署 speech_dist 到 EAI_BOX 并安装 systemd 用户服务。"""

    def __init__(
        self,
        ip: str,
        user: str,
        password: str,
        remote_dir: str | None = None,
        *,
        force_models: bool = False,
    ) -> None:
        self.ip = ip
        self.user = user
        self.password = password
        self.remote_dir = remote_dir or f"/home/{user}/MyProj/speech_dist"
        self.remote_models_dir = f"/home/{user}/{REMOTE_MODELS_DIR}"
        self.force_models = force_models
        self._client = None
        self._steps: list[dict] = []
        self._proxy_proc = None
        self._pc_ip = ""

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
            if not self._prepare_pc_proxy():
                return {"ok": False, "msg": "PC 代理未就绪，无法安装依赖（不使用盒子网络）", "steps": self._steps}
            self._step("创建目录", f"mkdir -p {self.remote_dir}/engines {self.remote_models_dir}")
            self._transfer_code()
            self._sync_models()
            self._step(
                "安装依赖(setup.sh)",
                f"cd {self.remote_dir} && PROXY=http://{self._pc_ip}:{PC_PROXY_PORT} bash setup.sh",
                timeout=900,
            )
            self._write_env()
            self._install_service()
            self._enable_linger()
            self._verify_health()
            ok = all(s["ok"] for s in self._steps)
            msg = "部署完成，盒子端推理服务已就绪" if ok else "部署未完全成功，见步骤详情"
            return {"ok": ok, "msg": msg, "steps": self._steps}
        finally:
            self._stop_pc_proxy()
            client.close()

    # ─── 前置：PC 代理 ───

    def _prepare_pc_proxy(self) -> bool:
        ok_ip, pc_ip = self._run("echo $SSH_CONNECTION | awk '{print $1}'", timeout=5)
        pc_ip = pc_ip.strip()
        if not ok_ip or not pc_ip:
            self._steps.append({"name": "探测 PC IP", "ok": False, "output": "无法从 SSH_CONNECTION 获取 PC IP"})
            return False
        self._pc_ip = pc_ip
        proc, ok, diagnostic = _ensure_pc_proxy()
        self._proxy_proc = proc
        tag = "自动启动" if proc else "已运行"
        self._steps.append(
            {
                "name": f"PC 代理(:{PC_PROXY_PORT})",
                "ok": ok,
                "output": f"就绪（{tag}），box 经 http://{pc_ip}:{PC_PROXY_PORT} 下载\n{diagnostic}" if ok else diagnostic,
            }
        )
        return ok

    def _stop_pc_proxy(self) -> None:
        if self._proxy_proc is None:
            return
        try:
            self._proxy_proc.terminate()
            self._proxy_proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                self._proxy_proc.kill()
            except Exception:  # noqa: BLE001
                pass
        self._proxy_proc = None

    # ─── SSH 基础 ───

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

    def _transfer_code(self) -> None:
        sftp = self._client.open_sftp()
        transferred: list[str] = []
        try:
            for p in LOCAL_SPEECH_DIST.iterdir():
                if p.is_dir():
                    continue
                if (
                    p.name in _SKIP_NAMES
                    or p.name.endswith(".pid")
                    or p.name.endswith(".pyc")
                    or p.name.endswith(".pyo")
                    or "__pycache__" in p.name
                ):
                    continue
                remote_path = f"{self.remote_dir}/{p.name}"
                data = p.read_bytes()
                if b"\r\n" in data:
                    data = data.replace(b"\r\n", b"\n")
                    sftp.putfo(BytesIO(data), remote_path)
                else:
                    sftp.put(str(p), remote_path)
                sftp.chmod(remote_path, p.stat().st_mode)
                transferred.append(p.name)
            # engines 子目录
            for p in (LOCAL_SPEECH_DIST / "engines").iterdir():
                if p.is_file() and not p.name.endswith((".pyc", ".pyo")):
                    remote_path = f"{self.remote_dir}/engines/{p.name}"
                    data = p.read_bytes()
                    if b"\r\n" in data:
                        data = data.replace(b"\r\n", b"\n")
                        sftp.putfo(BytesIO(data), remote_path)
                    else:
                        sftp.put(str(p), remote_path)
                    transferred.append(f"engines/{p.name}")
            self._steps.append(
                {"name": "传输代码", "ok": True, "output": f"{len(transferred)} 个文件: " + ", ".join(transferred)}
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": "传输代码", "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _sync_models(self) -> None:
        sftp = self._client.open_sftp()
        try:
            sources = build_model_sources()
            report = sync_models(sftp, sources, self.remote_models_dir, force=self.force_models)
            label = "全量重传" if report["force"] else "增量同步"
            self._steps.append(
                {
                    "name": f"传输模型({label})",
                    "ok": True,
                    "output": (
                        f"共 {report['total']} 个文件，本次上传 {report['uploaded']}，跳过 {report['skipped']}"
                        + ("（强制重传）" if report["force"] else "")
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": "传输模型", "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _write_env(self) -> None:
        # .env 已随 speech_dist 传到盒子；只把 BRIDGE_TARGET_HOST patch 为盒子视角的 PC IP（日志推送目标）
        cmd = (
            f"cd {self.remote_dir} && "
            "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
            'sed -i "s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/" .env && '
            "grep -E 'HOST|PORT|PROVIDER|ENGINE' .env"
        )
        self._step("同步 .env（含 PC IP）", cmd)

    def _install_service(self) -> None:
        unit = UNIT_TEMPLATE.format(remote_dir=self.remote_dir)
        write_cmd = (
            f"mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/{SERVICE_NAME} <<'UNITEOF'\n{unit}UNITEOF"
        )
        self._step("写 systemd unit", write_cmd)
        self._step("daemon-reload", "XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user daemon-reload")
        self._step("enable", f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user enable {SERVICE_NAME}")
        self._step("restart(启动)", f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user restart {SERVICE_NAME}")

    def _enable_linger(self) -> None:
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

    def _verify_health(self) -> None:
        """从 PC 请求盒子 /health 验证服务就绪（最多 ~30s）。"""
        ready = False
        detail = ""
        for _ in range(12):
            try:
                resp = httpx.get(f"http://{self.ip}:8765/health", timeout=2.5)
                if resp.status_code == 200:
                    data = resp.json()
                    ready = bool(data.get("ready"))
                    detail = f"ready={ready} checks={data.get('checks')}"
                    if ready:
                        break
                else:
                    detail = f"HTTP {resp.status_code}"
            except Exception as exc:  # noqa: BLE001 - 服务尚未就绪，继续轮询
                detail = str(exc)[:200]
            time.sleep(2.5)
        self._steps.append(
            {"name": "健康验证(/health)", "ok": ready, "output": "盒子端推理服务已就绪" if ready else f"未就绪: {detail}"}
        )


