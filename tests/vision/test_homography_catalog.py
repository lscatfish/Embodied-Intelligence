"""标定层目录：通过公开 interface 验证完整生命周期。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

import embodied_agent.calibration.homography_catalog as catalog_module
from embodied_agent.calibration.homography_catalog import (
    DEFAULT_LAYER,
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    CatalogChange,
    ChangeKind,
    HomographyCatalog,
    LayerDraft,
    LayerNotFoundError,
    LayerRef,
    LayerScope,
)
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.opencv.homography import HomographyModel

pytest.importorskip("cv2")


def _model() -> HomographyModel:
    model = HomographyModel()
    model.calibrate(
        [
            ((0.0, 0.0), (0.0, 0.0)),
            ((100.0, 0.0), (10.0, 0.0)),
            ((0.0, 100.0), (0.0, 10.0)),
            ((100.0, 100.0), (10.0, 10.0)),
        ]
    )
    return model


def _draft(
    waypoint: str = "source_area_obs",
    name: str = DEFAULT_LAYER,
    *,
    purpose: str | None = None,
    anchor_z: float = 0.2,
) -> LayerDraft:
    return LayerDraft(
        ref=LayerRef(LayerScope(waypoint, purpose), name),
        model=_model(),
        anchor_z=anchor_z,
        calibration_pose=RobotPose(x=0.1, y=0.2, z=0.3, qw=1.0),
    )


def test_publish_exposes_layer_and_preserves_json_contract(tmp_path):
    catalog = HomographyCatalog(tmp_path)

    stored = catalog.publish(_draft(name="fine", anchor_z=0.23))
    scope = catalog.inspect("source_area_obs").scope()

    assert stored.ref.name == "fine"
    assert scope.default.ref.name == "fine"
    assert [layer.ref.name for layer in scope.layers] == ["fine"]
    assert scope.default.anchor_z == pytest.approx(0.23)
    assert scope.default.model.transform(100.0, 100.0) == pytest.approx((10.0, 10.0))
    data = json.loads((tmp_path / "source_area_obs" / "fine.json").read_text(encoding="utf-8"))
    assert data["waypoint"] == "source_area_obs"
    assert data["layer"] == "fine"
    assert data["purpose"] is None
    assert data["anchor_z"] == pytest.approx(0.23)
    assert data["schema_version"] == 2
    assert data["revision_id"] == stored.revision_id
    assert data["calibration_pose"] == {"x": 0.1, "y": 0.2, "z": 0.3, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0}
    assert data["fingerprint"] == stored.fingerprint


def test_same_name_recalibration_gets_new_revision_and_fingerprint(tmp_path):
    catalog = HomographyCatalog(tmp_path)

    first = catalog.publish(_draft(name="fine"))
    second = catalog.publish(_draft(name="fine"))

    assert first.revision_id != second.revision_id
    assert first.fingerprint != second.fingerprint


def test_default_selection_and_deletion_share_one_scope(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    catalog.publish(_draft(name="a"))
    catalog.publish(_draft(name="b"))

    catalog.choose_default(LayerRef(LayerScope("source_area_obs"), "b"))
    assert catalog.inspect("source_area_obs").scope().default.ref.name == "b"

    assert catalog.discard_layer(LayerRef(LayerScope("source_area_obs"), "b")) is True
    scope = catalog.inspect("source_area_obs").scope()
    assert scope.default.ref.name == "a"
    assert [layer.ref.name for layer in scope.layers] == ["a"]

    with pytest.raises(LayerNotFoundError):
        catalog.choose_default(LayerRef(LayerScope("source_area_obs"), "ghost"))


def test_purpose_scopes_never_fall_back_to_flat_layers(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    flat_dir = tmp_path / "target_area_obs"
    flat_dir.mkdir()
    (flat_dir / "legacy.json").write_text(
        json.dumps(
            {
                "waypoint": "target_area_obs",
                "layer": "legacy",
                "purpose": None,
                "anchor_z": 0.19,
                "matrix": _model().matrix.tolist(),
            }
        ),
        encoding="utf-8",
    )
    catalog.publish(_draft("target_area_obs", "floor", purpose=PURPOSE_TRAY_FLOOR, anchor_z=0.20))
    catalog.publish(_draft("target_area_obs", "top", purpose=PURPOSE_TRAY_BLOCK_TOP, anchor_z=0.24))

    waypoint = catalog.inspect("target_area_obs")

    assert [scope.scope.purpose for scope in waypoint.scopes] == [PURPOSE_TRAY_FLOOR, PURPOSE_TRAY_BLOCK_TOP]
    assert waypoint.scope(PURPOSE_TRAY_FLOOR).default.ref.name == "floor"
    assert waypoint.scope(PURPOSE_TRAY_BLOCK_TOP).default.anchor_z == pytest.approx(0.24)
    assert all(layer.ref.name != "legacy" for scope in waypoint.scopes for layer in scope.layers)


def test_old_format_layer_is_not_migrated_or_read(tmp_path):
    legacy = tmp_path / "source_area_obs.json"
    legacy.write_text(
        json.dumps({"waypoint": "source_area_obs", "height": 0.21, "matrix": _model().matrix.tolist()}),
        encoding="utf-8",
    )
    catalog = HomographyCatalog(tmp_path)

    scope = catalog.inspect("source_area_obs").scope()

    assert scope.layers == ()
    assert scope.default is None
    assert legacy.exists()


def test_reprojection_warning_layer_does_not_replace_current_default_without_force(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    good = catalog.publish(_draft(name="good"))
    warning_model = HomographyModel.from_matrix(_model().matrix, reprojection_error=4.0, point_count=4)
    warning = catalog.publish(replace(_draft(name="warning"), model=warning_model))

    assert warning.error_excessive is True
    assert catalog.inspect("source_area_obs").scope().default.ref.name == good.ref.name

    with pytest.raises(ValueError, match="强制"):
        catalog.choose_default(warning.ref)
    catalog.choose_default(warning.ref, force=True)
    assert catalog.inspect("source_area_obs").scope().default.ref.name == "warning"


def test_same_name_recalibration_with_warning_clears_its_previous_default(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    catalog.publish(_draft(name="same"))
    warning_model = HomographyModel.from_matrix(_model().matrix, reprojection_error=4.0, point_count=4)

    catalog.publish(replace(_draft(name="same"), model=warning_model))

    assert catalog.inspect("source_area_obs").scope().default is None


def test_delete_default_only_repairs_to_non_warning_layer(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    warning_model = HomographyModel.from_matrix(_model().matrix, reprojection_error=4.0, point_count=4)
    catalog.publish(replace(_draft(name="a_warning"), model=warning_model))
    catalog.publish(_draft(name="b_good"))
    catalog.publish(_draft(name="c_default"))

    catalog.discard_layer(LayerRef(LayerScope("source_area_obs"), "c_default"))

    assert catalog.inspect("source_area_obs").scope().default.ref.name == "b_good"


def test_purpose_default_events_reconcile_without_affecting_other_scope(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    floor_scope = LayerScope("target_area_obs", PURPOSE_TRAY_FLOOR)
    catalog.publish(_draft("target_area_obs", "floor_a", purpose=PURPOSE_TRAY_FLOOR))
    catalog.publish(_draft("target_area_obs", "floor_b", purpose=PURPOSE_TRAY_FLOOR))
    catalog.publish(_draft("target_area_obs", "top", purpose=PURPOSE_TRAY_BLOCK_TOP))

    catalog.discard_layer(LayerRef(floor_scope, "floor_b"))
    waypoint = catalog.inspect("target_area_obs")
    assert waypoint.scope(PURPOSE_TRAY_FLOOR).default.ref.name == "floor_a"
    assert waypoint.scope(PURPOSE_TRAY_BLOCK_TOP).default.ref.name == "top"

    warning_model = HomographyModel.from_matrix(_model().matrix, reprojection_error=4.0, point_count=4)
    catalog.publish(replace(_draft("target_area_obs", "floor_a", purpose=PURPOSE_TRAY_FLOOR), model=warning_model))
    waypoint = catalog.inspect("target_area_obs")
    assert waypoint.scope(PURPOSE_TRAY_FLOOR).default is None
    assert waypoint.scope(PURPOSE_TRAY_BLOCK_TOP).default.ref.name == "top"


def test_change_notification_observes_persisted_state(tmp_path):
    observed: list[str] = []
    catalog: HomographyCatalog

    def on_change(change: CatalogChange) -> None:
        assert change.kind is ChangeKind.RELOAD
        observed.append(catalog.inspect(change.waypoint).scope().default.ref.name)

    catalog = HomographyCatalog(tmp_path, on_change=on_change)

    catalog.publish(_draft(name="fine"))

    assert observed == ["fine"]


def test_discard_waypoint_is_idempotent_and_notifies_runtime(tmp_path):
    observed: list[CatalogChange] = []
    catalog = HomographyCatalog(tmp_path, on_change=observed.append)
    catalog.publish(_draft(name="fine"))
    observed.clear()

    catalog.discard_waypoint("source_area_obs")
    catalog.discard_waypoint("source_area_obs")

    assert observed == [
        CatalogChange("source_area_obs", ChangeKind.REMOVE),
        CatalogChange("source_area_obs", ChangeKind.REMOVE),
    ]
    assert catalog.inspect("source_area_obs").scope().layers == ()


def test_write_paths_notify_all_subscribers_without_gui_route(tmp_path):
    """「写入即通知」是机制（issue #401）：不经 gui 路由的直接写入也触发全部订阅者。"""
    observed_a: list[CatalogChange] = []
    observed_b: list[CatalogChange] = []
    catalog = HomographyCatalog(tmp_path)
    catalog.add_subscriber(observed_a.append)
    catalog.add_subscriber(observed_b.append)

    catalog.publish(_draft(name="fine"))
    catalog.choose_default(LayerRef(LayerScope("source_area_obs"), "fine"))
    catalog.discard_layer(LayerRef(LayerScope("source_area_obs"), "fine"))
    catalog.discard_waypoint("source_area_obs")

    expected = [
        CatalogChange("source_area_obs", ChangeKind.RELOAD),
        CatalogChange("source_area_obs", ChangeKind.RELOAD),
        CatalogChange("source_area_obs", ChangeKind.RELOAD),
        CatalogChange("source_area_obs", ChangeKind.REMOVE),
    ]
    assert observed_a == expected
    assert observed_b == expected


def test_on_change_kwarg_registers_first_subscriber(tmp_path):
    """构造参数 on_change 保留为「注册首订阅者」的便捷写法，与 add_subscriber 并存。"""
    via_kwarg: list[CatalogChange] = []
    via_add: list[CatalogChange] = []
    catalog = HomographyCatalog(tmp_path, on_change=via_kwarg.append)
    catalog.add_subscriber(via_add.append)

    catalog.publish(_draft(name="fine"))

    expected = [CatalogChange("source_area_obs", ChangeKind.RELOAD)]
    assert via_kwarg == expected
    assert via_add == expected


def test_subscriber_exception_does_not_block_others(tmp_path):
    """单个订阅者异常不阻断其余订阅者与写入方（异常保护照 speech client 先例）。"""
    observed: list[CatalogChange] = []
    catalog = HomographyCatalog(tmp_path)

    def broken(change: CatalogChange) -> None:
        raise RuntimeError(f"订阅者处理失败: {change.waypoint}")

    catalog.add_subscriber(broken)
    catalog.add_subscriber(observed.append)

    layer = catalog.publish(_draft(name="fine"))

    assert layer.ref.name == "fine"
    assert observed == [CatalogChange("source_area_obs", ChangeKind.RELOAD)]


def test_remove_subscriber_stops_notifications(tmp_path):
    observed: list[CatalogChange] = []

    def subscriber(change: CatalogChange) -> None:
        observed.append(change)

    catalog = HomographyCatalog(tmp_path)
    catalog.add_subscriber(subscriber)
    catalog.remove_subscriber(subscriber)
    catalog.remove_subscriber(subscriber)  # 未注册的回调静默忽略

    catalog.publish(_draft(name="fine"))

    assert observed == []


def test_inventory_returns_all_persisted_observation_points(tmp_path):
    catalog = HomographyCatalog(tmp_path)
    catalog.publish(_draft("source_area_obs", "source"))
    catalog.publish(_draft("scene_obs", "scene"))

    inventory = catalog.inventory()

    assert [view.waypoint for view in inventory.waypoints] == ["scene_obs", "source_area_obs"]
    assert inventory.waypoint("source_area_obs").scope().default.ref.name == "source"


class TestGoldenByteContract:
    """golden 字节级锁定（issue #399 最高风险点）：层内容指纹对 pose dict 浮点 repr
    取 SHA-256，持久化拆装收编后层文件/指纹必须逐位不变，否则存量标定层与绑定样本全失效。

    fixture（tests/vision/fixtures/homography_layer_golden.json 等）由收编前代码生成；
    本类用相同输入经公开 publish 重放，断言字节与指纹常量双锁定。
    """

    _FIXED_REVISION = "00000000-0000-4000-8000-000000000000"
    _GOLDEN_CONTENT_SHA256 = "9934eeb1e5e3bc33771dadbf06ea2cc2be789f6dbdc0c3c0d4bc5723f2b04d80"
    _GOLDEN_FINGERPRINT = "bc13b26289b5d6b6e8e1d03ad89742f073b2e4f01795db4fc0b7506705689ecb"
    _FIXTURES = Path(__file__).parent / "fixtures"

    @staticmethod
    def _golden_draft() -> LayerDraft:
        model = HomographyModel()
        model.calibrate(
            [
                ((0.0, 0.0), (0.0, 0.0)),
                ((100.0, 0.0), (10.0, 0.0)),
                ((0.0, 100.0), (0.0, 10.0)),
                ((100.0, 100.0), (10.0, 10.0)),
                ((50.0, 50.0), (5.0, 5.0)),
            ]
        )
        return LayerDraft(
            ref=LayerRef(LayerScope("source_area_obs"), DEFAULT_LAYER),
            model=model,
            anchor_z=0.2,
            calibration_pose=RobotPose(x=0.1, y=-0.25, z=0.3, qw=0.999, qx=0.01, qy=-0.02, qz=0.03),
            calibrated_at="2026-08-01T10:00:00",
        )

    def test_republish_reproduces_golden_bytes_and_fingerprints(self, tmp_path, monkeypatch):
        monkeypatch.setattr(catalog_module, "uuid4", lambda: self._FIXED_REVISION)
        catalog = HomographyCatalog(tmp_path)

        stored = catalog.publish(self._golden_draft())

        layer_bytes = (tmp_path / "source_area_obs" / f"{DEFAULT_LAYER}.json").read_bytes()
        meta_bytes = (tmp_path / "source_area_obs" / "_meta.json").read_bytes()
        assert layer_bytes == (self._FIXTURES / "homography_layer_golden.json").read_bytes()
        assert meta_bytes == (self._FIXTURES / "homography_meta_golden.json").read_bytes()
        assert stored.revision_id == self._FIXED_REVISION
        assert stored.content_sha256 == self._GOLDEN_CONTENT_SHA256
        assert stored.fingerprint == self._GOLDEN_FINGERPRINT

    def test_golden_layer_loads_with_fingerprint_and_pose_intact(self, tmp_path):
        """存量层文件（收编前字节）照常通过指纹校验加载，读侧归一化语义保留。"""
        layer_dir = tmp_path / "source_area_obs"
        layer_dir.mkdir(parents=True)
        golden = (self._FIXTURES / "homography_layer_golden.json").read_bytes()
        (layer_dir / f"{DEFAULT_LAYER}.json").write_bytes(golden)
        (layer_dir / "_meta.json").write_bytes((self._FIXTURES / "homography_meta_golden.json").read_bytes())

        catalog = HomographyCatalog(tmp_path)
        scope = catalog.inspect("source_area_obs").scope()

        assert scope.default is not None
        assert scope.default.fingerprint == self._GOLDEN_FINGERPRINT
        assert scope.default.content_sha256 == self._GOLDEN_CONTENT_SHA256
        golden_pose = json.loads(golden.decode("utf-8"))["calibration_pose"]
        assert scope.default.calibration_pose.to_dict() == golden_pose
