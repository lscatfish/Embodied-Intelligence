# SPDX-License-Identifier: Apache-2.0
"""本地语音服务 HTTP 端口占用检查。

为 Web GUI「检查端口」按钮提供诊断：语音端口（9765）当前是否被占用、
被哪个进程占用——EAI_BOX 侧第三方 SpeechReleaseServer 曾抢占语音端口
（端口 8765 → 9765 迁移的动因），现场需要一眼看出端口落在谁手里。
"""

from __future__ import annotations

import os
import subprocess

from embodied_agent.gui.ops.speech.service import LocalSpeechServiceManager


def process_name_by_pid(pid: int) -> str | None:
    """反查 PID 对应进程名（Windows tasklist，POSIX ps），查不到返回 None。

    subprocess 解码显式 ``errors="replace"``：中文 Windows 的 tasklist 输出
    含本地化文本（GBK 编码），默认解码会抛 UnicodeDecodeError（同
    service.py::find_pid_by_port 的 issue #711 教训）。
    """
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                errors="replace",
            ).stdout.strip()
            # 无匹配时 tasklist 输出 "INFO: ..." 提示行而非 CSV，只有引号开头的才是数据行
            for line in out.splitlines():
                if line.startswith('"'):
                    return line.split('","', 1)[0].strip('"')
            return None
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout.strip()
        return out or None
    except Exception:  # noqa: BLE001
        return None


class SpeechPortChecker:
    """组装本地语音 HTTP 端口占用报告。

    端口探测与 PID 反查复用 LocalSpeechServiceManager 既有唯一实现
    （is_running / find_pid_by_port），本类只补进程名解析与报告组装。
    """

    def __init__(self, service: LocalSpeechServiceManager) -> None:
        self._service = service

    def check(self) -> dict:
        """检查语音端口占用，返回面向前端的诊断结果。"""
        port = self._service.port
        pid = self._service.find_pid_by_port()
        if pid is not None:
            name = process_name_by_pid(pid)
            owner = f"PID {pid}（{name}）" if name else f"PID {pid}"
            return {
                "ok": True,
                "port": port,
                "in_use": True,
                "pid": pid,
                "process_name": name,
                "msg": f"端口 {port} 已被 {owner} 占用，语音服务无法绑定该端口，请先释放",
            }
        if self._service.is_running():
            return {
                "ok": True,
                "port": port,
                "in_use": True,
                "pid": None,
                "process_name": None,
                "msg": f"端口 {port} 可连接但反查不到监听进程（权限不足或非 LISTENING 状态），疑似被占用",
            }
        return {
            "ok": True,
            "port": port,
            "in_use": False,
            "pid": None,
            "process_name": None,
            "msg": f"端口 {port} 未被占用，语音服务可正常绑定",
        }
