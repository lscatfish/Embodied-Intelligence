# SPDX-License-Identifier: Apache-2.0
"""agent/height 测试共享装配（测试数据单一事实源，L1 服务对象测试）。

fake 只伪造数据（make_transition 用真实 ``ObservationTransition`` 契约构造
最小入参，替代早期鸭子桩——测试与生产契约同源），生产数学（支撑面+块高换算、
mm→m）由生产模块直接 import 复用，不在测试侧复刻。
"""

from __future__ import annotations

from pathlib import Path

from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.models import BlockObservation, ObservationTransition
from embodied_agent.vision.models import (
    BlockMeasurement,
    HeightQuality,
    ObservationSnapshot,
)
from robot_protocol.pose import RobotPose


def make_transition(kind: str, instance_id: str) -> ObservationTransition:
    """最小观察轨迹事件工厂（#1355 后真实 ObservationTransition 契约）。

    测试只锁定 kind/instance_id 消费口径；其余字段（scope/位置/板变换/证据）
    取工厂默认空值（生产消费者只读这两字段）。
    """
    return ObservationTransition(
        kind=kind,
        scope="block",
        instance_id=instance_id,
        previous_xy_m=None,
        current_xy_m=None,
        board_transform=None,
        evidence_ids=(),
        reason="test",
    )


def make_measurement(
    *,
    instance_id: str = "inst-1",
    color: str = "RED",
    height_m: float | None = 0.030,
    quality_status: str = "valid",
    size_mm: float = 30.0,
) -> BlockMeasurement:
    """构造一次多目测量结果；顶面接触 Z 取 0.05m + 块高（仅测试数据）。"""
    return BlockMeasurement(
        instance_id=instance_id,
        color=color,
        size_mm=size_mm,
        top_contact_z_m=(0.05 + height_m) if height_m is not None else None,
        top_world_z_m=None,
        height_m=height_m,
        bound_frame_id="frame-1",
        quality=HeightQuality(status=quality_status),
        evidence_ids=(f"ev-{instance_id}-1",),
        xy_m=(0.10, 0.20),
        angle_deg=0.0,
        capture_pose=RobotPose(x=0.4, y=0.0, z=0.3),
        bound_image_path="img.jpg",
    )


def make_instance(
    *,
    instance_id: str = "inst-1",
    color: str = "RED",
    size_mm: float = 30.0,
    center: tuple[float, float] | None = (0.10, 0.20),
) -> BlockObservation:
    return BlockObservation(
        instance_id=instance_id,
        color=color,
        size_mm=size_mm,
        center_xy_m=center,
        top_contact_z_m=None,
        angle_deg=0.0,
        region_roles=(),
        evidence_ids=(),
    )


def make_frame(*, session_id: str = "s1", revision: int = 1) -> ObservationSnapshot:
    return ObservationSnapshot(
        session_id=session_id,
        snapshot_revision=revision,
        site_id="site-1",
        waypoint="wp-1",
        stage="height_catalog",
        image_path="img.jpg",
        captured_at="2026-09-04T00:00:00+00:00",
        capture_pose=RobotPose(x=0.4, y=0.0, z=0.3),
        color_candidates=(),
        tray_slots=(),
        task_card_precheck=None,
        evidence_ids=(f"frame-{revision}",),
    )


def make_service(tmp_path: Path) -> tuple[ManualHeightProfileStore, BlockHeightService]:
    """构造真实 ProfileStore（tmp_path）+ 真实 Service；无 I/O 替身。"""
    store = ManualHeightProfileStore(tmp_path / "assembly" / "manual_block_heights.json")
    return store, BlockHeightService(store)
