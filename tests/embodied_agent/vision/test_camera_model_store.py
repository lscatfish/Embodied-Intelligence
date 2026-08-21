"""CameraModelStore 持久化单测（issue #590 Slice B）：指纹/写入即通知/平面存档。"""

from __future__ import annotations

import json

import pytest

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


# ─── issue #649：平面存档缺省 + update_plane_archives ───


def test_publish_without_archives_roundtrip(tmp_path) -> None:
    """模块 1 发布相机模型、平面存档缺省：落盘 plane_archives=null，load 返回 None。"""
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    stored = store.publish(_make_model(), plane_archives=None)
    assert stored.plane_archives is None
    loaded = store.load()
    assert loaded is not None
    assert loaded.plane_archives is None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["plane_archives"] is None


def test_update_plane_archives_changes_fingerprint_and_notifies(tmp_path) -> None:
    """update_plane_archives：模型不变、新 revision/指纹、平面存档重写，订阅者通知一次。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    events: list[CameraModelChange] = []
    store.add_subscriber(events.append)
    before = store.publish(_make_model(), plane_archives=None)
    updated = store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204))
    assert updated.revision_id != before.revision_id
    assert updated.fingerprint != before.fingerprint
    assert updated.model.to_dict() == before.model.to_dict()  # 模型本身不变
    assert [e.kind for e in events] == [ChangeKind.RELOAD, ChangeKind.RELOAD]  # 发布 + 更新各通知一次
    loaded = store.load()
    assert loaded is not None
    assert loaded.fingerprint == updated.fingerprint
    assert loaded.plane_archives == PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204)


def test_update_plane_archives_requires_model(tmp_path) -> None:
    """相机模型未发布时 update_plane_archives 抛 ValueError（平面标定前置缺失）。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    with pytest.raises(ValueError, match="相机模型未发布"):
        store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.33, table_touch_z=0.12))


def test_cup_eccentricity_roundtrip_and_fingerprint(tmp_path) -> None:
    """杯尖偏心（issue #658）：随模型发布/读回；测量值变化 → 内容指纹变化（失效链触发）。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = store.publish(_make_model(), plane_archives=None, cup_eccentricity_xy=(0.0042, -0.0028))
    loaded = store.load()
    assert loaded is not None
    assert loaded.cup_eccentricity_xy == pytest.approx((0.0042, -0.0028), abs=1e-15)
    # 偏心不同 → 内容 sha 不同（同模型同存档）
    other = store.publish(_make_model(), plane_archives=None, cup_eccentricity_xy=(0.001, 0.0))
    assert other.content_sha256 != stored.content_sha256


def test_update_plane_archives_carries_cup_eccentricity(tmp_path) -> None:
    """模块 2 重写平面存档不丢杯尖偏心测量结果。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(_make_model(), plane_archives=None, cup_eccentricity_xy=(0.0042, -0.0028))
    store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.33, table_touch_z=0.12))
    loaded = store.load()
    assert loaded is not None
    assert loaded.cup_eccentricity_xy == pytest.approx((0.0042, -0.0028), abs=1e-15)
    assert loaded.plane_archives is not None


def test_legacy_file_without_eccentricity_key_loads(tmp_path) -> None:
    """v1 旧文件（无 cup_eccentricity_xy 键）按旧公式校验通过，偏心读为 None。"""
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    store.publish(_make_model(), plane_archives=None, cup_eccentricity_xy=(0.004, 0.0))
    data = json.loads(path.read_text(encoding="utf-8"))
    # 模拟旧格式：移除偏心键，内容 sha 回退旧公式（模型+存档）
    del data["cup_eccentricity_xy"]
    import hashlib

    content = {"model": data["model"], "plane_archives": data["plane_archives"]}
    data["content_sha256"] = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    identity = {"revision_id": data["revision_id"], "content_sha256": data["content_sha256"]}
    data["fingerprint"] = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = store.load()
    assert loaded is not None
    assert loaded.cup_eccentricity_xy is None


def test_backend_block_height_reader(tmp_path) -> None:
    """块高运行期读取点（issue #660）：全触摸链差分 = anchor 块顶触摸 − 盘面触摸；
    未标定/存档缺省返回 None。"""
    from camera_model_testkit import ANCHOR_TOUCH, build_backend

    _store, backend, archives = build_backend(tmp_path)
    assert backend.block_height_m() == pytest.approx(ANCHOR_TOUCH - archives.slot_floor_touch_z, abs=1e-12)
    # 存档缺省（模块 1 已发布、模块 2 未标定）→ None
    bare_store = CameraModelStore(tmp_path / "bare.json")
    bare_store.publish(_make_model(), plane_archives=None)
    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

    bare_backend = OpenCVDetectBackend.load_all(bare_store)
    assert bare_backend.block_height_m() is None
