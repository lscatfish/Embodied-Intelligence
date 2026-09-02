# SPDX-License-Identifier: Apache-2.0
"""Web 可见性策略：push_log 处一处裁决"哪些日志下发到前端"。

规则：
- debug 级隐藏（仅落盘；心跳已在 logs/reader 降为 debug，自然被隐藏）。
- info 级按 (module, action) 节流 _DEDUP_WINDOW_S：窗口内首条下发、后续抑制，窗口外下一条重置。
  仅对 agent 源（module 非空）节流；speech/eai_box 事件驱动（module 空）不节流。
- error/warning 永不抑制（异常必上浮）。

落盘由各源上游（AgentLogger / pc_service / eai_bridge）负责，本策略只控制 WebSocket 下发。
是"Web 显示重要模块级调用与崩溃"这一可见性策略的单一拥有点（locality）。
"""

from __future__ import annotations

import time

# info 节流窗口（秒）：同一 (module, action) 在窗口内只下发首条，防轮询刷屏
_DEDUP_WINDOW_S = 2.0


class VisibilityPolicy:
    """push_log 的可见性裁决。stateful：保留各 (module, action) 最近下发时间。"""

    def __init__(self) -> None:
        self._last_emit: dict[tuple[str, str], float] = {}

    def visible(self, entry: dict) -> bool:
        """entry 是否下发到前端 WebSocket。"""
        level = str(entry.get("level", "info")).lower()
        if level == "debug":
            return False
        if level == "info":
            module = entry.get("module", "")
            # 仅 agent 源（有 module+action）节流；speech/eai_box 事件驱动不节流
            if module:
                key = (module, entry.get("action", ""))
                now = time.monotonic()
                last = self._last_emit.get(key)
                if last is not None and now - last < _DEDUP_WINDOW_S:
                    return False
                self._last_emit[key] = now
        return True
