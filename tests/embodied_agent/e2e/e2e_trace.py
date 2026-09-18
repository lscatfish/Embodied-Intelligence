# SPDX-License-Identifier: Apache-2.0
"""任务二 E2E JSONL 追踪日志（#1852：安全裁判移动与追踪日志）。

``E2ETraceWriter``：e2e 测试侧共享的追加式 JSONL 事件流写手——每行恰一个
JSON 对象（python/json 与 jq 可独立解析），固定顶层字段，所有文件写入经
``asyncio.to_thread``（禁止阻塞事件循环）。测试侧诊断留痕专用（#1853
TraceRecorder 是内存记录型 logger，与本文件 JSONL 落盘职责不同）。

顶层字段（schema_version="1"）：

===============  =========================================================
字段             内容
===============  =========================================================
schema_version   "1"
run_id           本次运行标识（测试侧生成，如 "judge-<时间戳>"）
wall_time        ISO8601 带时区（UTC）
mono_ms          ``time.monotonic()`` 毫秒（int，单调不减）
event            事件名（见下方事件词表）
source           发射方（"harness" / "judge" / 步骤源色等）
seq              步骤序号（步边界事件携带，非步事件 None）
phase            生产相位（直驱边界不可得时 None）
layout           rig 布局名（构造期固定，如 "bj1-3"）
payload          事件负载（见各消费方）
===============  =========================================================

事件词表（#1852 最小集）：run_started / layout_loaded / calibration_touch /
geometry_published / step_started / source_observed / target_observed / pick /
place / release / recheck / judge_move / step_finished / error / run_finished
——直驱 harness 只在 ``execute_one`` 步边界发射（收敛口径，见
test_task2_parsed_flow.run_parsed_tasks）；词表全集供后续细粒度接入。
二进制图片绝不入 JSONL：只记路径 + fingerprint（``image_fingerprint`` sha256
前 16 位）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = "1"

# 事件词表（最小集，#1852 契约）：直驱边界只发射其中步边界子集，全集登记在此
# 供 emit 侧拼写对齐与后续接入
EVENTS: tuple[str, ...] = (
    "run_started",
    "layout_loaded",
    "calibration_touch",
    "geometry_published",
    "step_started",
    "source_observed",
    "target_observed",
    "pick",
    "place",
    "release",
    "recheck",
    "judge_move",
    "step_finished",
    "error",
    "run_finished",
)

# 同一 run 内事件必须保持落盘顺序：emit 为独占 await（单消费方顺序调用），
# to_thread 写入按提交序完成——禁止并发发射（docstring 契约，不另加锁）


def image_fingerprint(path: str | Path) -> str:
    """图像文件 sha256 前 16 位（同步原语；调用方在异步上下文经 to_thread 用）。"""
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return digest[:16]


class E2ETraceWriter:
    """追加式 JSONL 追踪写手（构造即锚定 run_id/layout，首次 emit 惰性开文件）。"""

    def __init__(self, path: Path, *, run_id: str, layout: str) -> None:
        self._path = Path(path)
        self._run_id = run_id
        self._layout = layout
        self._file = None
        self._closed = False

    @property
    def path(self) -> Path:
        """JSONL 落盘路径（只读）。"""
        return self._path

    async def emit(
        self,
        event: str,
        *,
        source: str,
        seq: int | None = None,
        phase: str | None = None,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        """追加一行事件（文件打开/写入/flush 全部经 to_thread，不阻塞事件循环）。

        close 后再 emit 抛 RuntimeError（基础契约，纯逻辑测试锁定）。
        """
        if self._closed:
            raise RuntimeError(f"trace 已关闭，拒绝发射事件 {event!r}: {self._path}")
        record = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self._run_id,
            "wall_time": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "mono_ms": int(time.monotonic() * 1000),
            "event": event,
            "source": source,
            "seq": seq,
            "phase": phase,
            "layout": self._layout,
            "payload": dict(payload) if payload is not None else None,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        await asyncio.to_thread(self._write_line, line)

    def _write_line(self, line: str) -> None:
        """同步写行（只在 to_thread 中执行）：惰性开文件 + 追加 + flush。"""
        if self._file is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self._path.open("a", encoding="utf-8", newline="\n")
        self._file.write(line)
        self._file.flush()

    async def close(self) -> None:
        """关闭落盘文件（幂等：重复 close 无操作）。"""
        if self._closed:
            return
        self._closed = True
        if self._file is not None:
            file, self._file = self._file, None
            await asyncio.to_thread(file.close)
