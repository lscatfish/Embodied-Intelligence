# SPDX-License-Identifier: Apache-2.0
"""统一日志。写文件 + 推送 GUI。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


class AgentLogger:
    """统一日志。JSONL 格式，按启动时间命名文件。"""

    def __init__(self, log_dir: str = "data/logs", gui=None):
        self._gui = gui
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        filename = f"{datetime.now():%Y%m%d_%H%M%S}.log"
        self._file = open(log_path / filename, "a", encoding="utf-8")

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        """记录一条日志。写文件（全量） + 推送 Socket.IO（level 透传，前端按等级过滤）。

        level: "debug"（wire 级收发，默认不在 Web 显示） | "info" | "warning" | "error"
        """
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "module": module,
            "action": action,
            "data": data,
            "level": level,
        }
        line = json.dumps(entry, ensure_ascii=False)
        self._file.write(line + "\n")
        self._file.flush()
        if self._gui:
            self._gui.push_log(entry)

    def close(self) -> None:
        self._file.close()
