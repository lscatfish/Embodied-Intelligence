# SPDX-License-Identifier: Apache-2.0
"""本地语音服务 HTTP 端口占用检查。

为 Web GUI「检查端口」按钮提供诊断：语音端口（9765）当前是否被占用、
被哪个进程占用、被占用时建议改用哪个空闲端口——EAI_BOX 侧第三方
SpeechReleaseServer 曾抢占语音端口（8765 → 9765 迁移的动因），端口被抢
只能换端口，故诊断顺带给出可替代的空闲端口（仅提示，不自动改配置）。
"""

from __future__ import annotations

import os
import socket
import subprocess
from collections.abc import Callable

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


def first_free_port(start: int, is_free: Callable[[int], bool], tries: int = 20) -> int | None:
    """返回 start 之上第一个 is_free 为真的候选端口，连续 tries 个不可用则 None。

    近邻空闲端口选择的唯一实现：本机版（suggest_free_port）用 bind 探测当
    is_free，盒子版（api/eai.py 测试连接）用 ss 监听集合当 is_free。
    """
    for candidate in range(start + 1, start + 1 + tries):
        if is_free(candidate):
            return candidate
    return None


def suggest_free_port(start: int, tries: int = 20) -> int | None:
    """返回 start 之上第一个可 bind 的空闲端口，连续 tries 个不可用则 None。

    bind 探测（非 connect）才能判定「本进程可绑定」；建议到实际改配之间
    存在 TOCTOU 窗口，故只作提示，调用方不得据此自动改配置。
    """

    def _bind_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("", port))
            except OSError:
                return False
            return True

    return first_free_port(start, _bind_free, tries)


def _with_port_suggestion(msg: str, port: int) -> str:
    """占用态消息追加空闲端口建议；探测无果时原样返回。"""
    suggested = suggest_free_port(port)
    if suggested is None:
        return msg
    return f"{msg}；建议改用空闲端口 {suggested}（仅提示，不会自动修改配置）"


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
                "msg": _with_port_suggestion(
                    f"端口 {port} 已被 {owner} 占用，语音服务无法绑定该端口，请先释放",
                    port,
                ),
            }
        if self._service.is_running():
            return {
                "ok": True,
                "port": port,
                "in_use": True,
                "pid": None,
                "process_name": None,
                "msg": _with_port_suggestion(
                    f"端口 {port} 可连接但反查不到监听进程（权限不足或非 LISTENING 状态），疑似被占用",
                    port,
                ),
            }
        return {
            "ok": True,
            "port": port,
            "in_use": False,
            "pid": None,
            "process_name": None,
            "msg": f"端口 {port} 未被占用，语音服务可正常绑定",
        }
