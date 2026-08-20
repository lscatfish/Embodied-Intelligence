"""CameraModelStore 持久化单测（issue #590 Slice B）：指纹/写入即通知/平面存档。"""

from __future__ import annotations

import json

from embodied_agent.calibration.camera_model_store import (
    CameraModelChange,
    CameraModelStore,
    ChangeKind,
    PlaneArchives,
    StoredCameraModel,
)
from embodied_agent.vision.opencv.camera_model import CameraModelQuality, GlobalCameraModel
from robot_protocol.pose import RobotPose


def _make_model() -> GlobalCameraModel:
    return GlobalCameraModel(
        focal_px=1108.5,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(-0.18, 0.06, 0.0008, -0.0006),
        h1=(1.0, 0.0, 0.0001),
        h2=(0.0, 1.0, 0.0002),
        h3_ref=(10.0, 20.0, 1.0),
        w=(0.5, 0.0, 0.0),
        reference_pose=RobotPose(0.3, -0.25, 0.6, 1.0, 0.0, 0.0, 0.0),
        anchor_touch_z=0.36,
        quality=CameraModelQuality(0.1, 0.2, 27, 3),
    )


def _publish(store: CameraModelStore) -> StoredCameraModel:
    return store.publish(
        _make_model(),
        plane_archives=PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204),
    )


def test_publish_load_roundtrip(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = _publish(store)
    loaded = store.load()
    assert loaded is not None
    assert loaded.fingerprint == stored.fingerprint
    assert loaded.revision_id == stored.revision_id
    assert loaded.model.to_dict() == stored.model.to_dict()
    assert loaded.plane_archives == PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204)


def test_republish_yields_new_fingerprint(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    first = _publish(store)
    second = _publish(store)
    assert second.revision_id != first.revision_id
    assert second.fingerprint != first.fingerprint


def test_tampered_file_rejected(tmp_path) -> None:
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    _publish(store)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["model"]["focal_px"] = 999.0
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert store.load() is None


def test_missing_file_returns_none(tmp_path) -> None:
    assert CameraModelStore(tmp_path / "none.json").load() is None


def test_subscribers_notified(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    events: list[CameraModelChange] = []
    store.add_subscriber(events.append)
    _publish(store)
    store.discard()
    assert [event.kind for event in events] == [ChangeKind.RELOAD, ChangeKind.REMOVE]
    store.remove_subscriber(events.append)
    _publish(store)
    assert len(events) == 2


def test_discard_semantics(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    assert store.discard() is False
    _publish(store)
    assert store.discard() is True
    assert store.load() is None


def test_reference_pose_quaternion_normalized_on_publish(tmp_path) -> None:
    model = GlobalCameraModel(
        focal_px=1108.5,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(0.0, 0.0, 0.0, 0.0),
        h1=(1.0, 0.0, 0.0),
        h2=(0.0, 1.0, 0.0),
        h3_ref=(0.0, 0.0, 1.0),
        w=(0.0, 0.0, 0.0),
        reference_pose=RobotPose(0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0),  # qw<0 的负归一形态
        anchor_touch_z=0.36,
        quality=CameraModelQuality(0.0, 0.0, 9, 3),
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(model, plane_archives=PlaneArchives(slot_floor_touch_z=0.3, table_touch_z=0.1))
    loaded = store.load()
    assert loaded is not None
    assert loaded.model.reference_pose.qw == 1.0
