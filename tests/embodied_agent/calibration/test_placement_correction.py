# SPDX-License-Identifier: Apache-2.0
"""放置校正公开数学与存储接缝。"""

from __future__ import annotations

import json
import math

import pytest

from embodied_agent.calibration.placement.correction import (
    PlacementCorrectionStore,
    PlacementSample,
    mean_correction,
    relative_correction,
)
from robot_protocol.compensation_math import RigidCorrection, apply_correction
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rpy_to_quaternion


def _pose(*, x=0.0, y=0.0, z=0.0, yaw_deg=0.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, math.radians(yaw_deg))
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


def test_local_correction_round_trip_uses_flange_frame() -> None:
    raw = _pose(yaw_deg=90.0)
    local = RigidCorrection(translation=(0.01, 0.0, 0.002), quaternion=_pose(yaw_deg=5.0).quaternion)

    actual = apply_correction(raw, local)

    assert actual.x == pytest.approx(0.0, abs=1e-9)
    assert actual.y == pytest.approx(0.01)
    assert actual.z == pytest.approx(0.002)
    restored = relative_correction(raw, actual)
    assert restored.translation == pytest.approx(local.translation)
    assert quaternion_angle_deg(restored.quaternion, local.quaternion) == pytest.approx(0.0, abs=1e-7)


def test_markley_average_is_sign_invariant_and_normalized() -> None:
    q = _pose(yaw_deg=4.0).quaternion
    minus_q = tuple(-value for value in q)

    result = mean_correction(
        [
            RigidCorrection((0.001, 0.003, 0.005), q),
            RigidCorrection((0.003, 0.005, 0.007), minus_q),
        ]
    )

    assert result.translation == pytest.approx((0.002, 0.004, 0.006))
    assert math.sqrt(sum(value * value for value in result.quaternion)) == pytest.approx(1.0)
    assert result.quaternion[0] >= 0.0
    assert quaternion_angle_deg(result.quaternion, q) == pytest.approx(0.0, abs=1e-7)


def test_invalid_correction_input_fails_without_euler_fallback() -> None:
    with pytest.raises(ValueError, match="有限"):
        mean_correction([RigidCorrection((float("nan"), 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))])


def test_store_keeps_one_atomic_schema_file_per_sample_and_derives_mean(tmp_path) -> None:
    store = PlacementCorrectionStore(tmp_path)
    sample = PlacementSample.create(
        block_color="RED",
        tray_color="BLUE",
        layer_fingerprints={"source": "a", "tray_floor": "b", "tray_block_top": "c"},
        raw_pose=_pose(),
        approach_pose=_pose(z=0.002),
        actual_pose=_pose(x=0.001, z=0.002, yaw_deg=1.0),
        correction=RigidCorrection((0.001, 0.0, 0.002), _pose(yaw_deg=1.0).quaternion),
        abnormal=False,
        active=True,
        evidence={},
    )

    store.save_sample(sample)

    sample_path = tmp_path / "placement_correction" / "samples" / f"{sample.id}.json"
    assert sample_path.exists()
    assert not list(sample_path.parent.glob("*.tmp"))
    payload = json.loads(sample_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["correction"]["translation_m"] == pytest.approx([0.001, 0.0, 0.002])
    assert store.load_samples() == [sample]
    assert store.current_correction(
        {"source": "a", "tray_floor": "b", "tray_block_top": "c"}
    ).translation == pytest.approx((0.001, 0.0, 0.002))
    assert not (tmp_path / "placement_correction" / "offset.json").exists()


def test_deleting_sample_also_deletes_its_bound_evidence(tmp_path) -> None:
    store = PlacementCorrectionStore(tmp_path)
    sample = PlacementSample.create(
        block_color="RED",
        tray_color="BLUE",
        layer_fingerprints={"source": "a", "tray_floor": "b", "tray_block_top": "c"},
        raw_pose=_pose(),
        approach_pose=_pose(z=0.002),
        actual_pose=_pose(),
        correction=RigidCorrection(),
        abnormal=False,
        active=True,
        evidence={},
    )
    store.save_sample(sample)
    store.evidence_dir.mkdir(parents=True)
    evidence = store.evidence_dir / f"{sample.id}_block.jpeg"
    evidence.write_bytes(b"evidence")

    assert store.delete_sample(sample.id) is True
    assert not evidence.exists()


def test_invalid_sample_id_cannot_expand_evidence_delete_scope(tmp_path) -> None:
    store = PlacementCorrectionStore(tmp_path)
    store.evidence_dir.mkdir(parents=True)
    evidence = store.evidence_dir / "legitimate_block.jpeg"
    evidence.write_bytes(b"evidence")

    with pytest.raises(ValueError, match="UUID"):
        store.delete_sample("*")

    assert evidence.exists()


def test_store_round_trips_evidence_with_tuple_values(tmp_path) -> None:
    store = PlacementCorrectionStore(tmp_path)
    sample = PlacementSample.create(
        block_color="RED",
        tray_color="BLUE",
        layer_fingerprints={"source": "a", "tray_floor": "b", "tray_block_top": "c"},
        raw_pose=_pose(),
        approach_pose=_pose(z=0.002),
        actual_pose=_pose(),
        correction=RigidCorrection(),
        abnormal=False,
        active=True,
        evidence={"selected_pixel": {"corners_px": [(1.0, 2.0), (3.0, 4.0), (5.0, 6.0), (7.0, 8.0)]}},
    )

    store.save_sample(sample)

    stored = store.load_samples()[0]
    assert stored.evidence["selected_pixel"]["corners_px"] == [[1.0, 2.0], [3.0, 4.0], [5.0, 6.0], [7.0, 8.0]]
