# SPDX-License-Identifier: Apache-2.0
"""EvidenceStore 高度证据落盘测试（#1340 §11 / #1364 证据）。

测的是证据文件序列化口径：snapshot/changes 值对象 → JSON 文件。值对象由
height/models 直接构造（本测试不锁服务行为，服务行为归 height/test_service）。
"""

from __future__ import annotations

import json
from pathlib import Path

from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.height.models import (
    BlockHeightRecord,
    HeightRecordState,
    HeightSessionSnapshot,
    HeightSourceChange,
    HeightSourceMode,
)
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, UnresolvedAssemblyStep
from embodied_agent.vision.models import HeightQuality


def _catalog_snapshot() -> HeightSessionSnapshot:
    return HeightSessionSnapshot(
        session_id="s1",
        revision=2,
        mode=HeightSourceMode.MULTIVIEW,
        manual_profile_revision=1,
        records=(
            BlockHeightRecord(
                instance_id="inst-1",
                color="RED",
                height_m=0.03,
                source="multiview",
                state=HeightRecordState.VALID,
                measurement_revision=1,
                observed_top_contact_z_m=0.08,
                quality=HeightQuality(status="valid"),
                evidence_ids=("ev-1", "ev-2"),
            ),
        ),
        pending_mode=None,
    )


def test_save_height_catalog_writes_session_snapshot(tmp_path):
    evidence = EvidenceStore(str(tmp_path / "evidence"))

    path = evidence.save_height_catalog("s1", _catalog_snapshot())

    file = Path(path)
    assert file.name.startswith("height_catalog_s1_")
    payload = json.loads(file.read_text("utf-8"))
    assert payload["session_id"] == "s1"
    assert payload["revision"] == 2
    assert payload["mode"] == "multiview"
    assert payload["manual_profile_revision"] == 1
    assert payload["pending_mode"] is None
    assert len(payload["records"]) == 1
    record = payload["records"][0]
    assert record["instance_id"] == "inst-1"
    assert record["color"] == "RED"
    assert record["height_m"] == 0.03
    assert record["source"] == "multiview"
    assert record["state"] == "valid"
    assert record["measurement_revision"] == 1
    assert record["quality_status"] == "valid"
    assert record["evidence_ids"] == ["ev-1", "ev-2"]
    assert record["invalidated_reason"] is None


def test_save_height_source_changes_writes_each_change(tmp_path):
    evidence = EvidenceStore(str(tmp_path / "evidence"))
    changes = (
        HeightSourceChange(
            old_mode=HeightSourceMode.MULTIVIEW,
            requested_mode=HeightSourceMode.MANUAL,
            applied=True,
            effective_step=None,
            request_text="使用人工高度",
            reason="空闲立即生效",
            occurred_at="2026-09-04T00:00:00+00:00",
            session_id="s1",
        ),
        HeightSourceChange(
            old_mode=HeightSourceMode.MANUAL,
            requested_mode=HeightSourceMode.MULTIVIEW,
            applied=False,
            effective_step=3,
            request_text="切换到视觉测量",
            reason="步骤执行中，切换在下一步前生效",
            occurred_at="2026-09-04T00:01:00+00:00",
            session_id=None,  # 空闲/无会话切换照实落盘
        ),
    )

    path = evidence.save_height_source_changes("s1", changes)

    file = Path(path)
    assert file.name.startswith("height_source_changes_s1_")
    payload = json.loads(file.read_text("utf-8"))
    assert payload["session_id"] == "s1"
    assert len(payload["changes"]) == 2
    first = payload["changes"][0]
    assert first == {
        "session_id": "s1",
        "old_mode": "multiview",
        "requested_mode": "manual",
        "applied": True,
        "effective_step": None,
        "request_text": "使用人工高度",
        "reason": "空闲立即生效",
        "occurred_at": "2026-09-04T00:00:00+00:00",
    }
    assert payload["changes"][1]["session_id"] is None
    assert payload["changes"][1]["applied"] is False
    assert payload["changes"][1]["effective_step"] == 3


def test_save_assembly_records_raw_seq_counts_and_issues(tmp_path):
    """归一化任务证据（#1368 证据完整化）：逐条原始序号 + 三计数 + issues。

    生产路径传入 ``AssemblyResult``，证据补记 unresolved 计数与序号问题；
    不传时保持旧行为（仅归一化任务列表，不带计数字段语义由旧字段核对）。
    """
    evidence = EvidenceStore(str(tmp_path / "evidence"))
    result = AssemblyResult(
        tasks=[AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄", raw_seq="1")],
        unresolved_steps=(
            UnresolvedAssemblyStep(array_index=1, raw={"seq": 2, "block_color": "白"}, reason="颜色无效 block_color"),
        ),
        issues=("第2项 seq 为 3，与数组顺序不符，改用数组序号 2",),
        card_total=2,
        executable_total=1,
        unresolved_total=1,
        success=True,
        raw='{"tasks":[...]}',
    )

    path = evidence.save_assembly(result.tasks, "test-model", result.raw, result=result)

    payload = json.loads(Path(path).read_text("utf-8"))
    assert payload["model"] == "test-model"
    assert payload["card_total"] == 2
    assert payload["executable_total"] == 1
    assert payload["unresolved_total"] == 1
    assert payload["issues"] == list(result.issues)
    assert payload["tasks"] == [
        {
            "seq": 1,
            "raw_seq": "1",
            "block_color": "红",
            "target_kind": "tray",
            "target_color": "黄",
        }
    ]
    assert payload["raw"] == result.raw


def test_save_assembly_without_result_derives_counts_from_tasks(tmp_path):
    """不传 result 的旧调用形态：计数从 tasks 长度派生（unresolved/issues 缺省空）。"""
    evidence = EvidenceStore(str(tmp_path / "evidence"))
    task = AssemblyTask(seq=2, block_color="蓝", target_kind="block", target_color="红", raw_seq=2)

    path = evidence.save_assembly([task], "test-model", "raw")

    payload = json.loads(Path(path).read_text("utf-8"))
    assert payload["tasks"] == [
        {"seq": 2, "raw_seq": 2, "block_color": "蓝", "target_kind": "block", "target_color": "红"}
    ]
    assert payload["card_total"] == 1
    assert payload["executable_total"] == 1
    assert payload["unresolved_total"] == 0
    assert payload["issues"] == []
