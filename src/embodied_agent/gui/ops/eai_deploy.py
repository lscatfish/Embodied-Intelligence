# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX 一键部署：通过 paramiko（密码认证）传输 bridge_dist + setup + systemd 服务。

替代旧版 nohup 启动，统一用 systemd 用户服务（崩溃重启 Restart=always、linger 持久化）。
逻辑等价于 deploy/linux/remote_deploy.py，但改用 paramiko（密码认证）以便从 Web GUI 触发。

网络策略：盒子安装**默认走 PC 代理（proxy.py :18080）**，绝不直接使用盒子网络。
部署时自动在 PC 拉起 proxy.py（若未运行），盒子 pip 经 http://<PC-IP>:18080 下载。

本模块同时是两部署器公共骨架的唯一实现（issue #1074）：`_SshDeployerBase` 收编
SSH 连接 / PC 代理 / 命令执行与步骤记录 / 传码 SFTP 生命周期 / 写 .env / systemd 安装 /
linger / deploy() 编排；`EaiBoxDeployer`（本模块）与 `SpeechBoxDeployer`
（gui/ops/speech/box_deploy.py）只登记差异点（模板字段 + 钩子），禁止再复制第三份骨架。

CLI 部署器（deploy/linux/remote_deploy.py）按 issue #1294 向本模块逻辑对齐（不并类），
并复用模块级共享件：`ensure_pc_proxy` / `stop_proxy_proc` / `normalize_crlf` /
`iter_dist_entries`（部署包条目范围唯一来源）。
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import paramiko

_log = logging.getLogger(__name__)


def spawn_with_file_log(cmd: list[str], log_path: Path, cwd: str | None = None) -> subprocess.Popen:
    """以文件重定向启动子进程（绝不使用 PIPE）。

    Windows 管道缓冲区（4~64KB）满后，若读端不消费，子进程的 stderr/stdout
    写入会永久阻塞——59s/87s/107s 语音服务冻结事故的根因：loguru 写 stderr
    堵在管道上，整个事件循环被冻住（loop_dump 栈转储实锤）。重定向到文件
    既无阻塞风险，又保留完整控制台输出供排查。
    返回的 Popen 附带 console_log_path / console_log_file（诊断与关闭用）。
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=cwd)
    except Exception:
        fh.close()
        raise
    proc.console_log_path = log_path  # type: ignore[attr-defined]
    proc.console_log_file = fh  # type: ignore[attr-defined]
    return proc


def tail_file(path: Path | None, limit: int = 800) -> str:
    """读文件尾部（进程早退时取错误输出；替代原 PIPE + communicate 的读法）。"""
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


REPO_ROOT = Path(__file__).resolve().parents[4]

# bridge_dist 在 PC 上的位置：项目根/deploy/linux/bridge_dist
LOCAL_DIST = REPO_ROOT / "deploy" / "linux" / "bridge_dist"

SERVICE_NAME = "eai-bridge.service"
# 对端互斥服务（盒子端推理包）：两语音服务抢同一麦克风/喇叭，绝不允许同时运行（issue #237）
PEER_SERVICE_NAME = "eai-speech.service"
PC_PROXY_PORT = 18080

UNIT_TEMPLATE = """[Unit]
Description=EAI_BOX Audio Bridge
After=network.target
Conflicts=eai-speech.service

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
SKIP_NAMES = {"venv", "logs", "__pycache__"}


def normalize_crlf(data: bytes) -> bytes:
    """CRLF→LF 归一（Windows 编辑的脚本在盒子上必须 LF）；无 CRLF 时返回原对象。"""
    return data.replace(b"\r\n", b"\n") if b"\r\n" in data else data


def iter_dist_entries(dist_dir: Path) -> list[tuple[Path, str]]:
    """枚举部署包待传输条目 → (本地路径, 远端相对路径)。

    条目范围唯一来源（issue #1294）：顶层文件 + engines/ 子目录文件；跳过 venv/logs/
    __pycache__/pid/pyc/pyo。GUI 部署器与 CLI（remote_deploy.py）共用，改动一处两端一致。
    """
    entries: list[tuple[Path, str]] = []
    for p in sorted(dist_dir.iterdir()):
        if p.is_dir() or p.name in SKIP_NAMES or p.name.endswith((".pid", ".pyc", ".pyo")):
            continue
        entries.append((p, p.name))
    engines = dist_dir / "engines"
    if engines.is_dir():
        for p in sorted(engines.iterdir()):
            if p.is_file() and not p.name.endswith((".pyc", ".pyo")):
                entries.append((p, f"engines/{p.name}"))
    return entries


def stop_proxy_proc(proc: subprocess.Popen | None) -> None:
    """停止部署器拉起的 PC 代理进程（None 则无操作；GUI 部署器与 CLI 共用，issue #1294）。"""
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def find_uv() -> str | None:
    """定位 uv 可执行文件（PATH + 常见安装路径）。"""
    uv = shutil.which("uv")
    if uv:
        return uv
    candidates = [
        Path.home() / ".local" / "bin" / "uv",
        Path.home() / ".local" / "bin" / "uv.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "uv" / "uv.exe",
        Path(os.environ.get("USERPROFILE", "")) / "uv" / "uv.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "uv" / "uv.exe",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def ensure_pc_proxy(port: int = PC_PROXY_PORT) -> tuple[subprocess.Popen | None, bool, str]:
    """确保 PC 代理（proxy.py）在 :port 运行。

    已运行 -> (None, True, msg)；未运行则自动拉起 `uv run --with proxy.py proxy`。
    返回 (proc, ok, diagnostic)：proc 非空表示由本次启动（需调用方停止），ok 表示端口可用，
    diagnostic 携带详细原因（用于前端展示）。
    """
    if port_open(port):
        return None, True, f"端口 {port} 已监听"

    uv = find_uv()
    if uv is None:
        return (
            None,
            False,
            "找不到 uv。请确保 uv 已安装并加入 PATH；或手动运行："
            "uv run --with proxy.py proxy --hostname 0.0.0.0 --port 18080",
        )

    cmd = [uv, "run", "--with", "proxy.py", "proxy", "--hostname", "0.0.0.0", "--port", str(port)]
    # 取证文件用 console_ 前缀 + REPO_ROOT 绝对路径：避开 log_reader 的 agent 源
    # glob（issue #124 排除约定，proxy_console_* 旧名会混入 agent 日志流，issue #1069）
    log_path = REPO_ROOT / "data" / "logs" / f"console_proxy_{datetime.now():%Y%m%d_%H%M%S}.log"
    try:
        proc = spawn_with_file_log(cmd, log_path)
    except Exception as exc:  # noqa: BLE001
        return None, False, f"启动 proxy 失败: {exc} (cmd: {' '.join(cmd)})"

    for _ in range(60):  # 最多等 30s（首次下载 proxy.py 可能较慢）
        if port_open(port):
            return proc, True, f"已自动启动 ({uv})"
        if proc.poll() is not None:
            err_text = tail_file(log_path)
            return None, False, f"proxy 进程启动后退出 (exit code {proc.returncode})；输出: {err_text or '(无输出)'}"
        time.sleep(0.5)

    proc.terminate()
    try:
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        pass
    err_text = tail_file(log_path)
    return None, False, f"30s 内 proxy 未绑定端口 {port}（首次下载可能超时）；输出: {err_text or '(无输出)'}"


class _SshDeployerBase:
    """EAI_BOX SSH 部署器骨架：两部署器公共逻辑的唯一实现（issue #1074）。

    骨架承载：deploy() 编排（SSH 连接 → PC 代理 → 创建目录 → 传输代码 → 增量负载 →
    安装依赖 → 写 .env → systemd 安装 → linger → 健康验证 → 关代理），以及
    `_run`/`_step`/`_prepare_pc_proxy`/`_stop_pc_proxy`/transfer 的 SFTP 生命周期/
    `_write_env`/`install_service`/`systemctl_cmd`/`_enable_linger`。

    子类只登记差异点，不复制骨架：
    - 必填模板字段：`SERVICE_NAME` / `PEER_SERVICE_NAME` / `UNIT_TEMPLATE` / `REMOTE_DIR_NAME`
      （远端安装目录名，拼进 `/home/<user>/MyProj/<name>`）；
    - 带缺省模板字段：`SETUP_TIMEOUT`（setup.sh 安装窗口）、`ENV_GREP_KEYS`（写 .env 后
      远端回显的键过滤模式）、`SUCCESS_MSG`（部署完成文案）、`TRANSFER_STEP_NAME` /
      `TRANSFER_COUNT_LABEL`（传输步骤展示）；
    - 必填钩子：`_upload_entries()`（枚举并上传本地部署包条目）；
    - 可选增强件（缺省 no-op，删除不影响流程其余步骤）：`_sync_extras()`（代码包之外的
      增量负载，如模型同步）、`_verify_health()`（部署后健康验证）；
    - 带缺省实现钩子：`_mkdir_cmd()`（缺省只建 remote_dir，子类按需扩展子目录）。
    """

    # ─── 模板字段（子类必填登记）───
    SERVICE_NAME: str
    PEER_SERVICE_NAME: str
    UNIT_TEMPLATE: str
    REMOTE_DIR_NAME: str

    # ─── 模板字段（带缺省，子类按需覆写）───
    SETUP_TIMEOUT = 600.0
    ENV_GREP_KEYS = "HOST|PORT"
    SUCCESS_MSG = "部署完成，服务已启动"
    TRANSFER_STEP_NAME = "传输文件"
    TRANSFER_COUNT_LABEL = "个"

    def __init__(
        self,
        ip: str,
        user: str,
        password: str,
        remote_dir: str | None = None,
        *,
        ssh_client: "paramiko.SSHClient | None" = None,
    ) -> None:
        """ssh_client 按 duck-typed 注入（SSHClient-like：exec_command/open_sftp/close）。

        注入时 deploy() 不自建连接且不 close（生命周期归调用方）；None 时 deploy()
        自建 paramiko + connect，finally 只关自建实例。
        """
        self.ip = ip
        self.user = user
        self.password = password
        self.remote_dir = remote_dir or f"/home/{user}/MyProj/{self.REMOTE_DIR_NAME}"
        # 注入的 SSH 客户端优先（duck-typed）；None 时 deploy() 自建 paramiko 连接
        self._client: "paramiko.SSHClient | None" = ssh_client
        self._steps: list[dict] = []
        self._proxy_proc: subprocess.Popen | None = None
        self._pc_ip = ""

    @property
    def steps(self) -> list[dict]:
        """部署步骤快照（进度查询用，随部署推进实时追加）。"""
        return list(self._steps)

    def deploy(self) -> dict:
        """执行全流程部署，返回 {ok, msg, steps}。阻塞，需在线程中调用。"""
        client = self._client
        owns_client = client is None
        if owns_client:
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
            self._step("创建目录", self._mkdir_cmd())
            self.transfer()
            self._sync_extras()
            self._step(
                "安装依赖(setup.sh)",
                f"cd {self.remote_dir} && PROXY=http://{self._pc_ip}:{PC_PROXY_PORT} bash setup.sh",
                timeout=self.SETUP_TIMEOUT,
            )
            self._write_env()
            self.install_service()
            self._enable_linger()
            self._verify_health()
            ok = all(s["ok"] for s in self._steps)
            msg = self.SUCCESS_MSG if ok else "部署未完全成功，见步骤详情"
            return {"ok": ok, "msg": msg, "steps": self._steps}
        finally:
            self._stop_pc_proxy()
            if owns_client:
                # 只关自建客户端：deployer 一次性对象，注入客户端生命周期归调用方
                # （与 #788 monitor 长生命周期"连注入也关"不同）
                client.close()

    # ─── 钩子（差异点）───

    def _mkdir_cmd(self) -> str:
        """创建远端目录的命令（缺省只建安装目录，子类按需扩展子目录/模型目录）。"""
        return f"mkdir -p {self.remote_dir}"

    def _sync_extras(self) -> None:
        """代码包之外的增量负载（可选增强件：缺省无额外负载）。"""

    def _verify_health(self) -> None:
        """部署后健康验证（可选增强件：缺省无验证步骤）。"""

    # ─── 前置：PC 代理 ───

    def _prepare_pc_proxy(self) -> bool:
        """探测 PC IP（盒子视角）+ 确保 PC 代理运行。失败返回 False。"""
        ok_ip, pc_ip = self._run("echo $SSH_CONNECTION | awk '{print $1}'", timeout=5)
        pc_ip = pc_ip.strip()
        if not ok_ip or not pc_ip:
            self._steps.append({"name": "探测 PC IP", "ok": False, "output": "无法从 SSH_CONNECTION 获取 PC IP"})
            return False
        self._pc_ip = pc_ip
        proc, ok, diagnostic = ensure_pc_proxy()
        self._proxy_proc = proc
        tag = "自动启动" if proc else "已运行"
        self._steps.append(
            {
                "name": f"PC 代理(:{PC_PROXY_PORT})",
                "ok": ok,
                "output": (
                    f"就绪（{tag}），box 经 http://{pc_ip}:{PC_PROXY_PORT} 下载\n{diagnostic}" if ok else diagnostic
                ),
            }
        )
        return ok

    def _stop_pc_proxy(self) -> None:
        stop_proxy_proc(self._proxy_proc)
        self._proxy_proc = None

    # ─── SSH 基础 ───

    def _run(self, cmd: str, timeout: float = 60.0, *, stdin_data: str | None = None) -> tuple[bool, str]:
        """执行远端命令；stdin_data 非空时经 stdin 通道写入（如 sudo -S 密码，#1072/#1294）。"""
        stdin, stdout, stderr = self._client.exec_command(cmd, timeout=timeout)
        if stdin_data is not None:
            # sudo -S 从 stdin 读密码：密码绝不内插进命令串（shell 元字符会破坏命令语义）
            stdin.write((stdin_data + "\n").encode())
            stdin.flush()
        stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        status = stdout.channel.recv_exit_status()
        return status == 0, (out + err).strip()

    def _step(self, name: str, cmd: str, timeout: float = 60.0) -> None:
        ok, out = self._run(cmd, timeout=timeout)
        self._steps.append({"name": name, "ok": ok, "output": out[-2000:]})
        if not ok:
            _log.warning("deploy step %s failed: %s", name, out[-500:])

    # ─── 步骤 ───

    @staticmethod
    def _put_normalized(sftp, local: Path, remote_path: str) -> None:
        """上传单个文件；含 CRLF 时归一化为 LF（Windows 编辑的脚本在盒子上必须 LF）。"""
        data = local.read_bytes()
        normalized = normalize_crlf(data)
        if normalized is not data:
            sftp.putfo(BytesIO(normalized), remote_path)
        else:
            sftp.put(str(local), remote_path)

    def transfer(self) -> None:
        """传输部署包代码到盒子（SFTP 生命周期与步骤记录在骨架，条目枚举在钩子）。"""
        sftp = self._client.open_sftp()
        transferred: list[str] = []
        try:
            self._upload_entries(sftp, transferred)
            self._steps.append(
                {
                    "name": self.TRANSFER_STEP_NAME,
                    "ok": True,
                    "output": f"{len(transferred)} {self.TRANSFER_COUNT_LABEL}: " + ", ".join(transferred),
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._steps.append({"name": self.TRANSFER_STEP_NAME, "ok": False, "output": str(exc)})
        finally:
            sftp.close()

    def _upload_entries(self, sftp, transferred: list[str]) -> None:
        """枚举并上传本地部署包条目（子类必填钩子，往 transferred 追加展示名）。"""
        raise NotImplementedError

    def _write_env(self) -> None:
        # .env 已随部署包传到盒子；只把 BRIDGE_TARGET_HOST patch 为盒子视角的 PC IP
        # （speech 端该键兼作日志推送目标）
        cmd = (
            f"cd {self.remote_dir} && "
            "PC_IP=$(echo $SSH_CONNECTION | awk '{print $1}') && "
            'sed -i "s/^AUBO_SPEECH_BRIDGE_TARGET_HOST=.*/AUBO_SPEECH_BRIDGE_TARGET_HOST=$PC_IP/" .env && '
            f"grep -E '{self.ENV_GREP_KEYS}' .env"
        )
        self._step("同步 .env（含 PC IP）", cmd)

    def install_service(self) -> None:
        unit = self.UNIT_TEMPLATE.format(remote_dir=self.remote_dir)
        write_cmd = f"mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/{self.SERVICE_NAME} <<'UNITEOF'\n{unit}UNITEOF"
        self._step("写 systemd unit", write_cmd)
        # daemon-reload 不需要服务名
        self._step("daemon-reload", "XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user daemon-reload")
        # 互斥（issue #237）：bridge 与 speech 两语音服务抢同一麦克风/喇叭，
        # 部署本包即停用对端；对端未安装时命令失败属正常，不阻塞部署
        self._step(
            "停用对端语音服务(互斥)",
            f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user disable --now {self.PEER_SERVICE_NAME} 2>&1 || true",
        )
        self._step("enable", self.systemctl_cmd("enable"))
        self._step("restart(启动)", self.systemctl_cmd("restart"))

    def systemctl_cmd(self, action: str) -> str:
        """构造 systemctl --user 命令（带 XDG_RUNTIME_DIR，非交互 SSH 下必需）。"""
        return f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action} {self.SERVICE_NAME}"

    def _enable_linger(self) -> None:
        """开启 linger，使服务在 SSH 会话结束后仍运行。root 免 sudo，否则 sudo -S。"""
        ok_uid, uid = self._run("id -u", timeout=5)
        if ok_uid and uid.strip() == "0":
            ok, out = self._run(f"loginctl enable-linger {self.user} 2>&1", timeout=15)
        else:
            # sudo -S 从 stdin 通道读密码（#1072/#1294）：命令串不含密码，
            # 含 shell 元字符的密码不再破坏命令语义
            ok, out = self._run(
                f"sudo -S loginctl enable-linger {self.user} 2>&1",
                timeout=15,
                stdin_data=self.password,
            )
        # 验证 linger 是否生效
        ok_v, verify = self._run(f"loginctl show-user {self.user} --value -p Linger 2>&1", timeout=10)
        lingering = ok_v and "yes" in verify.lower()
        # 失败时验证输出恒为非空 "no"，单取它会丢弃 enable-linger 的真实报错，两段都留（issue #1164）
        output = verify if lingering else f"enable-linger 输出: {out or '(空)'}\nshow-user 验证: {verify or '(空)'}"
        self._steps.append(
            {
                "name": "enable-linger(持久化)",
                "ok": lingering,
                "output": output[-500:],
            }
        )
        if not lingering:
            _log.warning(
                "linger 未生效，服务可能在 SSH 断开后停止；enable-linger 输出: %s；show-user 验证: %s",
                out,
                verify,
            )


class EaiBoxDeployer(_SshDeployerBase):
    """一键部署 bridge_dist 到 EAI_BOX 并安装 systemd 用户服务。"""

    # 模板字段登记（右侧取本模块级常量：模块常量是对外单一事实源，
    # api/eai.py、ops/speech/location.py、deploy/linux/remote_deploy.py 均从模块级导入）
    SERVICE_NAME = SERVICE_NAME
    PEER_SERVICE_NAME = PEER_SERVICE_NAME
    UNIT_TEMPLATE = UNIT_TEMPLATE
    REMOTE_DIR_NAME = "bridge_dist"

    def _upload_entries(self, sftp, transferred: list[str]) -> None:
        # LOCAL_DIST 取模块级（测试 monkeypatch 部署包目录的接缝）
        for local, rel in iter_dist_entries(LOCAL_DIST):
            remote_path = f"{self.remote_dir}/{rel}"
            self._put_normalized(sftp, local, remote_path)
            # 保留本地权限（setup.sh/start.sh 需要可执行位）
            sftp.chmod(remote_path, local.stat().st_mode)
            transferred.append(rel)
