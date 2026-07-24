"""本地 PC 语音服务生命周期管理。

提供 start/stop/status，让 Agent/Web GUI 可以控制 `embodied-agent speech pc`。
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from pathlib import Path

import httpx

from embodied_agent.config import AppConfig
from embodied_agent.gui.eai_deploy import _find_uv, _port_open
from embodied_agent.speech.config import SpeechConfig

_log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]


class LocalSpeechServiceManager:
    """在 PC 本机启动/停止 `embodied-agent speech pc`。

    与 EaiBoxDeployer 的 `_ensure_pc_proxy` 类似：检查端口、spawn uv、轮询等待。
    只管理由本类启动的进程；外部手动启动的服务也能被 status() 探测到。
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._speech_config = SpeechConfig()
        self._port = self._speech_config.pc_http_port
        self._url = config.speech_url
        self._proc: subprocess.Popen | None = None

    @property
    def url(self) -> str:
        return self._url

    def is_running(self) -> bool:
        """端口是否已被占用（不区分是否由本类启动）。"""
        return _port_open(self._port)

    def start(self) -> dict:
        """启动本地语音服务。"""
        if self.is_running():
            return {"ok": True, "msg": f"语音服务已在 {self._url} 运行"}

        uv = _find_uv()
        if uv is None:
            return {"ok": False, "msg": "找不到 uv，无法启动语音服务"}

        cmd = [uv, "run", "embodied-agent", "speech", "pc"]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

        for _ in range(60):  # 最多等 30s
            if self.is_running() and self._health_ready():
                return {"ok": True, "msg": f"语音服务已启动 ({self._url})"}
            if self._proc.poll() is not None:
                try:
                    _, stderr = self._proc.communicate(timeout=2)
                except Exception:  # noqa: BLE001
                    stderr = b""
                err_text = stderr.decode("utf-8", errors="replace")[-800:]
                self._proc = None
                detail = err_text or "无输出"
                return {"ok": False, "msg": f"语音服务启动后退出: {detail}"}
            time.sleep(0.5)

        # 端口开了但 health 没 ready，也算启动中，交给用户后续刷新
        if self.is_running():
            return {"ok": True, "msg": f"语音服务进程已启动，健康检查未完成 ({self._url})"}

        self._stop_proc()
        return {"ok": False, "msg": f"30s 内语音服务未绑定端口 {self._port}"}

    def stop(self) -> dict:
        """停止由本类启动的语音服务进程。"""
        if self._proc is None:
            # 尝试按进程名查找并终止（best effort）
            return self._stop_by_name()
        return self._stop_proc()

    def status(self) -> dict:
        """返回语音服务状态。"""
        running = self.is_running()
        reachable = False
        ready = False
        msg = "未运行"
        if running:
            reachable, ready, msg = self._health_status()
        return {
            "ok": True,
            "running": running,
            "reachable": reachable,
            "ready": ready,
            "url": self._url,
            "msg": msg,
        }

    def _health_ready(self) -> bool:
        try:
            resp = httpx.get(f"{self._url}/health", timeout=2.0)
            if resp.status_code == 200:
                return resp.json().get("ready", False)
        except Exception:  # noqa: BLE001
            pass
        return False

    def _health_status(self) -> tuple[bool, bool, str]:
        try:
            resp = httpx.get(f"{self._url}/health", timeout=2.0)
            if resp.status_code != 200:
                return True, False, f"HTTP {resp.status_code}"
            data = resp.json()
            ready = data.get("ready", False)
            return True, ready, "已就绪" if ready else "服务未就绪（模型检查失败）"
        except httpx.ConnectError:
            return True, False, "端口占用但 /health 不可达"
        except Exception as exc:  # noqa: BLE001
            return True, False, f"健康检查异常: {exc}"

    def _stop_proc(self) -> dict:
        if self._proc is None:
            return {"ok": False, "msg": "没有由 GUI 启动的语音服务进程"}
        try:
            self._proc.terminate()
            self._proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                self._proc.kill()
                self._proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._proc = None
        return {"ok": True, "msg": "语音服务已停止"}

    def _stop_by_name(self) -> dict:
        """当没有保存 proc 句柄时，尝试杀掉 'embodied-agent speech pc' 进程。"""
        killed = False
        try:
            # Windows
            if shutil.which("taskkill"):
                result = subprocess.run(
                    ["taskkill", "/F", "/IM", "python.exe", "/FI", "WINDOWTITLE eq embodied-agent speech pc"],
                    capture_output=True,
                    text=True,
                )
                if result.returncode == 0:
                    killed = True
            # POSIX
            if shutil.which("pkill"):
                result = subprocess.run(
                    ["pkill", "-f", "embodied-agent speech pc"],
                    capture_output=True,
                    text=True,
                )
                if result.returncode == 0:
                    killed = True
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"尝试停止外部语音服务失败: {exc}"}
        if killed:
            return {"ok": True, "msg": "已尝试停止语音服务"}
        return {"ok": False, "msg": "找不到由 GUI 启动的语音服务进程"}
