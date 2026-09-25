# SPDX-License-Identifier: Apache-2.0
"""本地 PC 语音服务生命周期管理。

提供 start/stop/status，让 Agent/Web GUI 可以控制 `embodied-agent speech pc`。
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from embodied_agent.config import AppConfig
from embodied_agent.gui.ops.eai_deploy import find_uv, port_open, spawn_with_file_log, tail_file
from embodied_agent.speech.client.health_probe import WORDING_LOCAL_SERVICE, probe_speech_health_sync
from embodied_agent.speech.config import SpeechConfig

_log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[5]


class LocalSpeechServiceManager:
    """在 PC 本机启动/停止 `embodied-agent speech pc`。

    与 EaiBoxDeployer 的 `ensure_pc_proxy` 类似：检查端口、spawn uv、轮询等待。
    start 只管理本类启动的进程；stop 按端口反查 PID，外部手动启动的服务也能停。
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

    @property
    def port(self) -> int:
        """本地语音服务 HTTP 端口（供端口占用检查等诊断复用）。"""
        return self._port

    @property
    def proc(self) -> subprocess.Popen | None:
        """当前托管进程（对外只读语义；写入仅供测试经 setter 注入，生产走 start/stop 生命周期）。"""
        return self._proc

    @proc.setter
    def proc(self, value: subprocess.Popen | None) -> None:
        self._proc = value

    def is_running(self) -> bool:
        """端口是否已被占用（不区分是否由本类启动）。"""
        return port_open(self._port)

    def start(self) -> dict:
        """启动本地语音服务。"""
        if self.is_running():
            return {"ok": True, "msg": f"语音服务已在 {self._url} 运行"}

        uv = find_uv()
        if uv is None:
            return {"ok": False, "msg": "找不到 uv，无法启动语音服务"}

        cmd = [uv, "run", "embodied-agent", "speech", "pc"]
        # stdout/stderr 重定向到文件，绝不用 PIPE：Windows 管道读端不消费时，
        # 子进程 loguru 写 stderr 会永久阻塞、冻结整个事件循环（loop_dump 实锤）
        # 文件名用 console_ 前缀（不是 speech_console_）：避开 FileLogTail/log_reader
        # 的 speech_* glob，否则原始文本行会遮蔽结构化 JSONL（issue #124）
        log_path = REPO_ROOT / "data" / "logs" / f"console_speech_{datetime.now():%Y%m%d_%H%M%S}.log"
        try:
            self._proc = spawn_with_file_log(cmd, log_path, cwd=str(REPO_ROOT))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

        for _ in range(60):  # 最多等 30s
            if self.is_running() and self.health_ready():
                return {"ok": True, "msg": f"语音服务已启动 ({self._url})"}
            if self._proc.poll() is not None:
                err_text = tail_file(getattr(self._proc, "console_log_path", None))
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
        """停止语音服务：先杀启动器进程，再按端口反查 PID 杀进程树。

        为什么两步都要：`uv run` 的 python 子进程在启动器被杀后会变孤儿
        （Windows 无信号转发），必须按监听端口找到真正的服务进程补杀；
        句柄丢失（服务已在运行 / Agent 重启过）时按端口杀也是唯一可靠路径。
        """
        if self._proc is not None:
            self._stop_proc()
        killed, detail = self._kill_by_port()
        if killed:
            # taskkill 返回不等于进程已退出：立即 start 会误判"已在运行"而不拉新进程。
            # 轮询等待端口真正释放；5s 后仍未释放说明杀失败（权限不足/进程受保护等），
            # 如实报失败，不把"已停止"的假象传给 GUI（issue #1070）。
            released = False
            for _ in range(20):  # 最多等 5s
                if not self.is_running():
                    released = True
                    break
                time.sleep(0.25)
            if not released:
                return {"ok": False, "msg": f"端口 {self._port} 仍被占用，停止失败"}
            return {"ok": True, "msg": f"语音服务已停止（{detail}）"}
        if self.is_running():
            return {"ok": False, "msg": f"端口 {self._port} 仍被占用，停止失败"}
        return {"ok": True, "msg": "语音服务已停止"}

    def status(self) -> dict:
        """返回语音服务状态。"""
        running = self.is_running()
        reachable = False
        ready = False
        msg = "未运行"
        if running:
            reachable, ready, msg = self.health_status()
        return {
            "ok": True,
            "running": running,
            "reachable": reachable,
            "ready": ready,
            "url": self._url,
            "msg": msg,
        }

    def health_ready(self) -> bool:
        # 就绪判定唯一实现：speech/health_probe.py（issue #410）
        return probe_speech_health_sync(self._url, timeout=2.0, wording=WORDING_LOCAL_SERVICE).ready

    def health_status(self) -> tuple[bool, bool, str]:
        # 本方法只在端口已开（is_running=True）时调用：HTTP 层任何结果都记 reachable=True
        result = probe_speech_health_sync(self._url, timeout=2.0, wording=WORDING_LOCAL_SERVICE)
        return True, result.ready, result.msg

    def _stop_proc(self) -> None:
        """终止启动器进程（uv 包装进程）。python 子进程由 _kill_by_port 补杀。"""
        if self._proc is None:
            return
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
            fh = getattr(self._proc, "console_log_file", None)
            if fh is not None:
                try:
                    fh.close()
                except Exception:  # noqa: BLE001
                    pass
            self._proc = None

    def _kill_by_port(self) -> tuple[bool, str]:
        """按监听端口反查 PID 并杀进程树。返回 (是否杀掉, 描述)。"""
        pid = self.find_pid_by_port()
        if pid is None:
            return False, ""
        try:
            if os.name == "nt":
                # /T 杀进程树（uv 的 python 子进程），/F 强制
                result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            else:
                result = subprocess.run(["kill", "-TERM", str(pid)], capture_output=True)
        except Exception:  # noqa: BLE001
            return False, ""
        if result.returncode != 0:
            # 权限不足 / PID 已失效 / 进程受保护：taskkill/kill 返回非零即杀失败（issue #1070）
            return False, f"终止命令返回非零（{result.returncode}，PID {pid}）"
        return True, f"PID {pid}"

    def find_pid_by_port(self) -> int | None:
        """查找监听 self._port 的进程 PID（Windows 用 netstat，POSIX 用 lsof）。

        subprocess 解码显式 ``errors="replace"``（issue #711）：中文 Windows 的
        netstat 输出 GBK 表头（「活动连接」首字节 0xbb），在 PYTHONUTF8=1 环境下
        默认解码会抛 UnicodeDecodeError——异常被吞后 PID 恒 None，stop() 误报端口
        占用/漏杀进程。表头行不参与解析（TCP 数据行全 ASCII），坏字节替换为 � 无碍。
        """
        try:
            if os.name == "nt":
                out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace").stdout
                for line in out.splitlines():
                    parts = line.split()
                    # TCP 行格式: TCP  0.0.0.0:9765  0.0.0.0:0  LISTENING  12345
                    if len(parts) >= 5 and parts[1].endswith(f":{self._port}") and "LISTENING" in line:
                        return int(parts[-1])
            else:
                out = subprocess.run(
                    ["lsof", "-ti", f":{self._port}"], capture_output=True, text=True, errors="replace"
                ).stdout.strip()
                if out:
                    return int(out.splitlines()[0])
        except Exception:  # noqa: BLE001
            return None
        return None
