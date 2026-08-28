# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX 日志推送接收。专用端口 WS 服务。

bridge（eai_bridge.py 的 _WsLogPushSink）通过 WS 把日志行推到本端口，
归一化后追加写 data/logs/eai_box_{ts}.log 并推 GUI。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path

try:
    from websockets.asyncio.server import serve
except Exception:  # pragma: no cover - 兼容回退
    from websockets.legacy.server import serve  # type: ignore[assignment]

from websockets.exceptions import ConnectionClosedError

from embodied_agent.gui.logs.reader import downgrade_heartbeat, normalize_entry

_log = logging.getLogger(__name__)


def parse_ingest_message(message) -> dict | None:
    """解析一条 EAI_BOX 推送消息为统一格式（模块级公开纯函数，issue #788）。

    bytes 先解码 → JSON 解析 → normalize_entry 归一化；坏消息降级为纯文本条目，
    非 dict 的合法 JSON（如数组/标量）返回 None 丢弃。
    """
    if isinstance(message, bytes):
        message = message.decode("utf-8", errors="replace")
    try:
        raw = json.loads(message)
    except (json.JSONDecodeError, ValueError):
        text = message.rstrip()
        return {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "source": "eai_box",
            "level": downgrade_heartbeat("info", text),
            "message": text,
            "module": "",
            "action": "",
        }
    if not isinstance(raw, dict):
        return None
    return normalize_entry(raw, "eai_box")


class LogIngestServer:
    """监听 log_ingest_port，接收 EAI_BOX bridge 推送的日志行。

    收到 -> 归一化 -> 追加写 data/logs/eai_box_{ts}.log -> gui.push_log()。
    """

    def __init__(self, gui, port: int, log_dir: str) -> None:
        self._gui = gui
        self._port = port
        self._log_dir = Path(log_dir)
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._file = None
        self._path: Path | None = None

    async def start(self) -> None:
        """启动 WS 服务（阻塞，需在后台任务中调用）。端口占用时降级记日志，不崩主进程。"""
        try:
            async with serve(self.handle_ws, "0.0.0.0", self._port):
                await asyncio.Future()  # 永久运行
        except Exception as exc:  # noqa: BLE001 - 采集降级
            _log.error("LogIngestServer 启动失败（端口 %s）：%s", self._port, exc)
        finally:
            # 服务停转（关停/取消/异常）即回收持久化文件句柄，不再等进程退出自然回收（issue #789）
            self.close()

    async def handle_ws(self, ws, *args) -> None:  # noqa: ANN001 - *args 兼容 legacy path 参数
        try:
            async for message in ws:
                entry = parse_ingest_message(message)
                if entry is None:
                    continue
                # 任何推送都算盒子存活证据（含 5s 心跳）——状态条被动探活的数据源
                # 盒子墙钟未校准会跳变，统一用 PC 接收时间打戳，保证与 PC 日志可按时间对齐
                entry["time"] = datetime.now().isoformat(timespec="milliseconds")
                self._gui.note_eai_box_activity()
                self.persist(entry)
                self._gui.push_log(entry)
        except ConnectionClosedError:
            # 盒子 bridge 退出/重连时推送连接随之断开，属正常断连，不打印异常堆栈
            _log.info("eai_box 日志推送连接断开（bridge 退出或重连）")

    @property
    def current_log_path(self) -> Path | None:
        """当前写入的日志文件路径（首次 persist 后可用；公开只读，issue #788）。"""
        return self._path

    def persist(self, entry: dict) -> None:
        """把已归一化 entry 追加写入当前日志文件（公开方法，issue #788）。"""
        if self._file is None:
            self._path = self._log_dir / f"eai_box_{datetime.now():%Y%m%d_%H%M%S}.log"
            self._file = open(self._path, "a", encoding="utf-8")
        self._file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._file.flush()

    def close(self) -> None:
        """显式关闭持久化文件句柄（公开方法，跟随 server 关停生命周期，issue #789）。

        幂等：可重复调用；close 后再 persist 会重新开新文件。
        """
        if self._file is not None:
            self._file.close()
            self._file = None
