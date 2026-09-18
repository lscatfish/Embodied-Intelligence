# SPDX-License-Identifier: Apache-2.0
"""E2ETraceWriter 纯逻辑契约测试（#1852，非 GPU）。

锁 JSONL 基础契约：每行恰一 JSON 对象、固定顶层字段齐、事件序与 seq 单调、
close 后 emit 抛错、图像 fingerprint 形态。GPU 场景消费（裁判移动 + 步边界
发射）见 test_task2_parsed_flow.test_judge_moves_and_trace。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from e2e_trace import SCHEMA_VERSION, E2ETraceWriter, image_fingerprint  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

# 用户裁决 2026-09-18：#1849 链新增 e2e 包整体不进 CI（含纯逻辑快测，与
# test_bj1_layout_rig 同口径；本地全量唯一验收，tests/AGENTS.md 登记）
pytestmark = pytest.mark.skipif(
    not webgl_available(),
    reason="用户裁决 2026-09-18：本 e2e 包（含纯逻辑快测）整体不进 CI，本地全量唯一验收口径",
)


_FIELDS = ("schema_version", "run_id", "wall_time", "mono_ms", "event", "source", "seq", "phase", "layout", "payload")


@pytest.fixture
def trace_path(tmp_path: Path) -> Path:
    return tmp_path / "trace" / "run.jsonl"


@pytest.mark.asyncio
async def test_jsonl_lines_parse_with_fixed_fields(tmp_path: Path, trace_path: Path) -> None:
    """逐行可独立解析 + 固定顶层字段齐 + seq 单调 + mono_ms 单调不减。"""
    writer = E2ETraceWriter(trace_path, run_id="unit", layout="test")
    await writer.emit("run_started", source="harness", payload={"steps": 2})
    for seq in (1, 2):
        await writer.emit("step_started", source="蓝", seq=seq, payload={})
        await writer.emit("step_finished", source="蓝", seq=seq, phase="released", payload={"status": "completed"})
    await writer.emit("run_finished", source="harness", payload={"status": "completed"})
    await writer.close()

    lines = trace_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6
    records = [json.loads(line) for line in lines]  # 每行恰一 JSON 对象（多对象/残行即炸）
    for record in records:
        assert set(_FIELDS) <= set(record)
        assert record["schema_version"] == SCHEMA_VERSION
        assert record["run_id"] == "unit" and record["layout"] == "test"
    assert [r["event"] for r in records] == [
        "run_started",
        "step_started",
        "step_finished",
        "step_started",
        "step_finished",
        "run_finished",
    ]
    seqs = [r["seq"] for r in records if r["event"].startswith("step_")]
    assert seqs == [1, 1, 2, 2], f"seq 非单调: {seqs}"
    monos = [r["mono_ms"] for r in records]
    assert all(a <= b for a, b in zip(monos, monos[1:])), "mono_ms 非单调"
    assert records[0]["payload"] == {"steps": 2} and records[-1]["payload"] == {"status": "completed"}
    # 非 payload 事件默认 None（固定字段恒在场）
    assert records[1]["phase"] is None


@pytest.mark.asyncio
async def test_emit_after_close_raises(trace_path: Path) -> None:
    """close 后 emit 抛 RuntimeError；重复 close 幂等。"""
    writer = E2ETraceWriter(trace_path, run_id="unit", layout="test")
    await writer.emit("run_started", source="harness")
    await writer.close()
    await writer.close()  # 幂等
    with pytest.raises(RuntimeError, match="已关闭"):
        await writer.emit("run_finished", source="harness")
    # 关闭前已落盘的行完好
    records = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in records] == ["run_started"]


@pytest.mark.asyncio
async def test_append_mode_and_image_fingerprint(tmp_path: Path, trace_path: Path) -> None:
    """追加写（两个 writer 序列接续不覆盖）+ fingerprint = sha256 前 16 位。"""
    image = tmp_path / "frame.jpg"
    image.write_bytes(b"fake-jpeg-bytes")
    first = E2ETraceWriter(trace_path, run_id="r1", layout="test")
    await first.emit("run_started", source="harness")
    await first.close()
    second = E2ETraceWriter(trace_path, run_id="r2", layout="test")
    await second.emit(
        "step_finished",
        source="蓝",
        seq=1,
        payload={"images": [{"path": str(image), "fingerprint": image_fingerprint(image)}]},
    )
    await second.close()
    records = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [r["run_id"] for r in records] == ["r1", "r2"], "追加写被覆盖"
    import hashlib

    assert records[1]["payload"]["images"][0]["fingerprint"] == hashlib.sha256(b"fake-jpeg-bytes").hexdigest()[:16]
