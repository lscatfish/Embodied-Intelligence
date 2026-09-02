# SPDX-License-Identifier: Apache-2.0
"""日志 ingest 时间戳测试：盒子墙钟不可信，PC 侧接收时用 PC 时间覆盖。

背景：盒子墙钟未校准会跳变（07-30 -> 06-05/06-06），原样保留导致 eai_box 日志
无法与 PC 日志按时间对齐。ingest 收到消息时统一打 PC 接收时间戳。
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest

from embodied_agent.gui.logs.ingest import LogIngestServer


class _FakeWs:
    """单次迭代的假 WS：按序吐出预设消息，耗尽后 StopAsyncIteration。"""

    def __init__(self, messages: list[str]) -> None:
        self._messages = messages

    def __aiter__(self) -> _FakeWs:
        return self

    async def __anext__(self) -> str:
        if self._messages:
            return self._messages.pop(0)
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_ingest_overwrites_box_wallclock_with_pc_time(tmp_path) -> None:
    """盒子推送的 time 字段（墙钟）被 PC 接收时间覆盖。"""
    gui = MagicMock()
    pushed: list[dict] = []
    gui.push_log = lambda entry: pushed.append(entry)
    server = LogIngestServer(gui, port=0, log_dir=str(tmp_path))

    box_time = "2026-06-06T00:00:00.000"  # 盒子跳变后的错误时间
    msg = f'{{"time":"{box_time}","level":"info","message":"hi","source":"eai_box"}}'
    await server.handle_ws(_FakeWs([msg]))

    assert pushed, "应推送一条日志"
    assert pushed[0]["time"] != box_time, "盒子墙钟时间应被覆盖"
    # PC 时间可解析（ISO 格式）
    datetime.fromisoformat(pushed[0]["time"])


@pytest.mark.asyncio
async def test_ingest_pc_time_monotonic_order(tmp_path) -> None:
    """多条消息的 PC 时间戳单调非递减（可按时间排序对齐 PC 日志）。"""
    gui = MagicMock()
    pushed: list[dict] = []
    gui.push_log = lambda entry: pushed.append(entry)
    server = LogIngestServer(gui, port=0, log_dir=str(tmp_path))

    msgs = [
        '{"time":"2026-06-05T00:00:00.000","level":"info","message":"a","source":"eai_box"}',
        '{"time":"2026-06-06T00:00:00.000","level":"debug","message":"hb alive","source":"eai_box"}',
    ]
    await server.handle_ws(_FakeWs(msgs))

    assert len(pushed) == 2
    times = [datetime.fromisoformat(e["time"]) for e in pushed]
    assert times[1] >= times[0], "PC 接收时间应单调非递减"
