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
