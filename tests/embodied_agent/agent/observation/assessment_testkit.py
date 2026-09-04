# SPDX-License-Identifier: Apache-2.0
"""assessment 测试数据与装配单一事实来源（issue #1333 W3a，L0/L1 纯函数层）。

托盘几何/位姿/探索快照工厂全部复用 ``tests/embodied_agent/agent/testkit_data``
（六槽 85mm 网格真值），不在此复制第二份；替身只有装配（真实 AssemblyWorkspace
+ None 补偿服务——assessment 消费路径不触补偿），不伪造生产数学。
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

# 复用 tests/agent 共享 testkit 数据（tests/embodied_agent/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from testkit_data import (  # noqa: E402
    FRAME_ANGLE_DEG,
    TARGET_POSE,
    TRAY_PRIORS,
    tray_baseline_submission,
)

from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.vision.models import (
    ColorCandidate,
    ObservationSnapshot,
    TaskCardPrecheck,
    TraySlotObservation,
)
from robot_protocol.colors import to_en
from robot_protocol.workspace_keys import constellation_key

# 英文色 → 槽心坐标（由 testkit_data 中文色真值派生，单一事实源）
TRAY_COLOR_PRIORS: dict[str, tuple[float, float]] = {to_en(zh): xy for zh, xy in TRAY_PRIORS.items()}
SIX_TRAY_COLORS: tuple[str, ...] = tuple(TRAY_COLOR_PRIORS)
SIX_SLOT_IDS: tuple[str, ...] = tuple(constellation_key("tray", color) for color in SIX_TRAY_COLORS)
# 源区远点（远离托盘网格 >0.5m，任何槽容差之外）：独立方块位
FAR_AWAY_XY: tuple[float, float] = (0.10, -0.20)


def make_workspace(*, baseline: bool = True) -> AssemblyWorkspace:
    """真实 AssemblyWorkspace（六槽基线可选建立）。

    补偿服务传 None：assessment 消费路径只走基线/关系/探索快照公开查询，
    不触碰补偿提交链路（那是 test_workspace 的 failure injection 职责）。
    """
    workspace = AssemblyWorkspace(None)
    if baseline:
        record_six_slot_baseline(workspace)
    return workspace


def record_six_slot_baseline(workspace: AssemblyWorkspace) -> None:
    """经公开接口 record_tray_baseline 建立六槽基线（槽位即建图先验）。"""
    submission, profile = tray_baseline_submission(slot_priors())
    workspace.record_tray_baseline(submission, profile=profile)


def register_instances(workspace: AssemblyWorkspace, instances: Mapping[str, str]) -> None:
    """经公开接口 register_instance_color 登记实例色（instance_id → 英文色）。

    生产 v2 下探索快照实体只含托盘槽直接观测（方块实体永不进 published
    entities），实例色登记侧唯一生产入口 = register_instance_color
    （publish_exploration 的实体登记在块侧已无实发路径）。
    """
    for instance_id, color in instances.items():
        workspace.register_instance_color(instance_id, color)


def occupy_slot(workspace: AssemblyWorkspace, instance_id: str, slot_color: str) -> None:
    """经公开接口建立 CONFIRMED 固连关系（reason 与生产 placement_action 一致）。"""
    workspace.record_block_on_slot(
        instance_id=instance_id, slot_id=constellation_key("tray", slot_color), reason="placement_action"
    )


def slot_priors() -> dict[str, tuple[float, float]]:
    """槽键（"T_RED" 式）→ 槽心坐标（tray_baseline_snapshot 入参形态）。"""
    return {constellation_key("tray", color): xy for color, xy in TRAY_COLOR_PRIORS.items()}


def slot_obs(
    color: str,
    center_xy_m: tuple[float, float],
    *,
    source: str = "direct_color",
    frame_angle_deg: float | None = FRAME_ANGLE_DEG,
    visible: bool = True,
    line_quality: float | None = None,
    occlusion_evidence: str | None = None,
    evidence_ids: tuple[str, ...] = (),
) -> TraySlotObservation:
    """世界系直接槽观测（detect_observation 产出形态）。

    line_quality/occlusion_evidence 供 #1339 W4 黑框线证据单帧消歧用例注入
    （默认无黑框匹配：两字段 None）。
    """
    return TraySlotObservation(
        slot_id=constellation_key("tray", color),
        color=color,
        center_xy_m=center_xy_m,
        frame_angle_deg=frame_angle_deg,
        source=source,
        visible=visible,
        line_quality=line_quality,
        evidence_ids=evidence_ids,
        occlusion_evidence=occlusion_evidence,
    )


def six_direct_slots(
    *, frame_angle_deg: float | None = FRAME_ANGLE_DEG, offset_xy: tuple[float, float] = (0.0, 0.0)
) -> list[TraySlotObservation]:
    """六色各一条直接槽观测，落在基线先验（可整体偏移/改框角）。"""
    return [
        slot_obs(color, (xy[0] + offset_xy[0], xy[1] + offset_xy[1]), frame_angle_deg=frame_angle_deg)
        for color, xy in TRAY_COLOR_PRIORS.items()
    ]


def direct_slots_for(colors: Sequence[str]) -> list[TraySlotObservation]:
    """指定色的直接槽观测（其余色缺席——部分可见场景）。"""
    return [slot_obs(color, TRAY_COLOR_PRIORS[color]) for color in colors]


def pixel_candidate(
    color: str,
    center_px: tuple[float, float] = (100.0, 100.0),
    *,
    quality: float = 0.9,
    candidate_id: str | None = None,
) -> ColorCandidate:
    """像素域颜色候选（detect 侧产出形态；quality 默认过正方形门）。"""
    return ColorCandidate(
        color=color,
        center_px=center_px,
        corners_px=(),
        area_px=2500.0,
        angle_deg=0.0,
        quality=quality,
        candidate_id=candidate_id,
    )


def precheck(
    matches: bool = True,
    *,
    visible: bool = True,
    complete: bool = True,
    readable: bool = True,
    parseable: bool = True,
    issues: tuple[str, ...] = (),
    reason: str = "",
) -> TaskCardPrecheck:
    """任务卡预检结构化结果。"""
    return TaskCardPrecheck(
        matches_expected_task=matches,
        visible=visible,
        complete=complete,
        readable=readable,
        parseable=parseable,
        issues=issues,
        reason=reason,
    )


def make_snapshot(
    *,
    tray_slots: Sequence[TraySlotObservation] = (),
    color_candidates: Sequence[ColorCandidate] = (),
    site_id: str = "obs_target",
    task_card_precheck: TaskCardPrecheck | None = None,
) -> ObservationSnapshot:
    """一次采图的不可变快照（拍帧上下文，target 区主观察位）。

    快照不再携带 blocks（ObservationSnapshot.blocks 已删除，issue #1331 W1）——
    块实体归关联/评估后置链路。
    """
    return ObservationSnapshot(
        session_id="test-session",
        snapshot_revision=1,
        site_id=site_id,
        waypoint="target_area_obs",
        stage="assembly",
        image_path="data/test/frame.jpg",
        captured_at="2026-09-03T00:00:00+00:00",
        capture_pose=TARGET_POSE,
        color_candidates=tuple(color_candidates),
        tray_slots=tuple(tray_slots),
        task_card_precheck=task_card_precheck,
        evidence_ids=(),
    )
