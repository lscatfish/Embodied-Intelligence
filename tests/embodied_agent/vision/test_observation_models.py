# SPDX-License-Identifier: Apache-2.0
"""观察数据契约值对象 L0 锁定（issue #1333）：可构造、不可变、快照完整装配。

五个 frozen dataclass（ColorCandidate/ObservationSite/TaskCardPrecheck/
TraySlotObservation/ObservationSnapshot）为纯数据契约，不承载业务方法；
物块实体身份 BlockObservation 已迁至 agent observation 域（issue #1331，
其不可变契约在 agent observation test_models 锁定）。本文件只走公开字段
断言，不测私有。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Literal

import pytest

from embodied_agent.vision.models import (
    ColorCandidate,
    ObservationSite,
    ObservationSnapshot,
    TaskCardPrecheck,
    TraySlotObservation,
)
from robot_protocol.pose import RobotPose


def _color_candidate(color: str = "RED") -> ColorCandidate:
    return ColorCandidate(
        color=color,
        center_px=(320.0, 240.0),
        corners_px=((300.0, 220.0), (340.0, 220.0), (340.0, 260.0), (300.0, 260.0)),
        area_px=1600.0,
        angle_deg=12.5,
        quality=0.95,
    )


def test_color_candidate_constructible_and_immutable() -> None:
    cand = _color_candidate()
    assert cand.color == "RED"
    assert cand.center_px == (320.0, 240.0)
    assert len(cand.corners_px) == 4
    assert cand.area_px == 1600.0
    assert cand.angle_deg == 12.5
    assert cand.quality == 0.95
    with pytest.raises(FrozenInstanceError):
        cand.color = "BLUE"


def test_color_candidate_candidate_id_defaults_none() -> None:
    """candidate_id 单点生成于 VisionService.detect_observation；其他链路缺省 None。"""
    cand = _color_candidate()
    assert cand.candidate_id is None
    with_candidate_id = ColorCandidate(
        color="RED",
        center_px=(320.0, 240.0),
        corners_px=((300.0, 220.0), (340.0, 220.0), (340.0, 260.0), (300.0, 260.0)),
        area_px=1600.0,
        angle_deg=12.5,
        quality=0.95,
        candidate_id="sess:1:0",
    )
    assert with_candidate_id.candidate_id == "sess:1:0"


def test_observation_site_constructible_and_immutable() -> None:
    site = ObservationSite(
        site_id="S1",
        waypoint="MAIN_OBS",
        priority=1,
        enabled=True,
        candidate_roles=("block_area", "tray_area"),
    )
    assert site.site_id == "S1"
    assert site.waypoint == "MAIN_OBS"
    assert site.priority == 1
    assert site.enabled is True
    assert site.candidate_roles == ("block_area", "tray_area")
    with pytest.raises(FrozenInstanceError):
        site.enabled = False


def test_task_card_precheck_constructible_and_immutable() -> None:
    precheck = TaskCardPrecheck(
        matches_expected_task=True,
        visible=True,
        complete=True,
        readable=True,
        parseable=True,
        issues=("模糊",),
        reason="卡片部分被遮挡",
    )
    assert precheck.matches_expected_task is True
    assert precheck.visible is True
    assert precheck.complete is True
    assert precheck.readable is True
    assert precheck.parseable is True
    assert precheck.issues == ("模糊",)
    assert precheck.reason == "卡片部分被遮挡"
    with pytest.raises(FrozenInstanceError):
        precheck.reason = "已改"


def test_tray_slot_source_literals_construct() -> None:
    samples: tuple[Literal["direct_line", "direct_color", "propagated"], ...] = (
        "direct_line",
        "direct_color",
        "propagated",
    )
    for source in samples:
        slot = TraySlotObservation(
            slot_id="T_RED",
            color="RED",
            center_xy_m=(0.30, -0.12),
            frame_angle_deg=2.0,
            source=source,
            visible=True,
            line_quality=0.8,
            evidence_ids=("ev-1",),
        )
        assert slot.source == source
        assert slot.visible is True


def test_observation_snapshot_full_assembly() -> None:
    pose = RobotPose(x=0.5, y=0.2, z=0.4, qw=1.0)
    snap = ObservationSnapshot(
        session_id="SESS-001",
        snapshot_revision=1,
        site_id="S1",
        waypoint="MAIN_OBS",
        stage="precheck",
        image_path="/tmp/cap.jpeg",
        captured_at="2026-09-03T10:00:00",
        capture_pose=pose,
        color_candidates=(_color_candidate(),),
        tray_slots=(
            TraySlotObservation(
                slot_id="T_RED",
                color="RED",
                center_xy_m=(0.30, -0.12),
                frame_angle_deg=None,
                source="direct_color",
                visible=True,
                line_quality=None,
                evidence_ids=("ev-1",),
            ),
        ),
        task_card_precheck=TaskCardPrecheck(
            matches_expected_task=True,
            visible=True,
            complete=True,
            readable=True,
            parseable=True,
            issues=(),
            reason="",
        ),
        evidence_ids=("ev-1", "ev-2"),
    )
    assert snap.session_id == "SESS-001"
    assert snap.snapshot_revision == 1
    assert snap.site_id == "S1"
    assert snap.waypoint == "MAIN_OBS"
    assert snap.stage == "precheck"
    assert snap.capture_pose == pose
    assert len(snap.color_candidates) == 1
    assert len(snap.tray_slots) == 1
    # ObservationSnapshot.blocks 已删除（issue #1331 W1）：快照不做实体容器
    assert not hasattr(snap, "blocks")
    assert snap.task_card_precheck is not None
    assert snap.task_card_precheck.matches_expected_task is True
    assert snap.evidence_ids == ("ev-1", "ev-2")
    with pytest.raises(FrozenInstanceError):
        snap.snapshot_revision = 2
