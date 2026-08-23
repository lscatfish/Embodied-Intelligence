"""文件 tail 监听。周期读增量，解析后推 GUI。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from embodied_agent.gui.log_reader import normalize_line

_log = logging.getLogger(__name__)


def latest_log_file(log_dir: Path, prefix: str) -> Path | None:
    """取最新匹配前缀的日志文件（glob + mtime + 文件名 tie-break + 排 console_*）。

    mtime 分辨率粗时（如 Windows FAT）按文件名（时间戳）tie-break；
    console_* 是 GUI 拉起子进程时的 stdout/stderr 崩溃取证文件，不属于任何日志源
    （issue #124，旧名 speech_console_* 会撞上 speech_ 前缀遮蔽 JSONL）。
    """
    files = [p for p in Path(log_dir).glob(f"{prefix}*.log") if not p.name.startswith("console_")]
    if not files:
        return None
    return max(files, key=lambda p: (p.stat().st_mtime, p.name))


class FileLogTail:
    """tail 目录下最新匹配前缀的文件，周期读增量，解析后推 GUI。

    支持轮转：检测到更新的同前缀文件 / 文件 truncate -> 重置 offset。
    采集异常隔离，不崩主循环。
    """

    def __init__(
        self,
        gui,
        log_dir: Path,
        prefix: str,
        source: str,
        interval: float = 0.5,
    ) -> None:
        self._gui = gui
        self._log_dir = Path(log_dir)
        self._prefix = prefix
        self._source = source
        self._interval = interval
        self._path: Path | None = None
        self._offset = 0
        self._buf = ""

    async def run(self) -> None:
        """循环读增量。文件不存在则等待。"""
        while True:
            try:
                await self._tick()
            except Exception as exc:  # noqa: BLE001 - 采集隔离
                _log.warning("FileLogTail(%s) tick failed: %s", self._source, exc)
            await asyncio.sleep(self._interval)

    async def _tick(self) -> None:
        latest = latest_log_file(self._log_dir, self._prefix)
        if latest is None:
            return
        # 文件轮转：切到更新的文件
        if self._path != latest:
            self._path = latest
            self._offset = 0
            self._buf = ""
        size = latest.stat().st_size
        if size < self._offset:  # truncate
            self._offset = 0
            self._buf = ""
        if size == self._offset:
            return
        with open(latest, "r", encoding="utf-8", errors="replace") as f:
            f.seek(self._offset)
            chunk = f.read(size - self._offset)
            self._offset = size
        self._buf += chunk
        # 按行切分，最后一段可能不完整，保留到 _buf 等下次
        *complete, self._buf = self._buf.split("\n")
        for line in complete:
            self._gui.push_log(normalize_line(line, self._source))
