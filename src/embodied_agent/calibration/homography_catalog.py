"""标定层目录：统一 Homography 标定层的存取、作用域、默认层与热更新生命周期。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from uuid import uuid4

import numpy as np

from embodied_agent.calibration.placement import normalize_quaternion
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.opencv.homography import HomographyModel

CALIB_DIR = Path("runtime_config/calibration/homography")
DEFAULT_LAYER = "default"
REPROJ_WARN_PX = 3.0
_META_FILE = "_meta.json"
HOMOGRAPHY_SCHEMA_VERSION = 2

PURPOSE_TRAY_FLOOR = "tray_floor"
PURPOSE_TRAY_BLOCK_TOP = "tray_block_top"
PURPOSES = (PURPOSE_TRAY_FLOOR, PURPOSE_TRAY_BLOCK_TOP)
PURPOSE_LABELS = {
    PURPOSE_TRAY_FLOOR: "托盘底板层（槽底，即物块下表面）",
    PURPOSE_TRAY_BLOCK_TOP: "槽内物块层（物块上表面）",
}
PURPOSE_WAYPOINTS = {"target_area_obs"}


class InvalidLayerScopeError(ValueError):
    """观测点与用途层组合不合法。"""


class LayerNotFoundError(LookupError):
    """指定标定层不存在。"""


class ChangeKind(Enum):
    """标定层变更后的运行时动作。"""

    RELOAD = "reload"
    REMOVE = "remove"


@dataclass(frozen=True)
class CatalogChange:
    """已完成持久化的标定层目录变更。"""

    waypoint: str
    kind: ChangeKind


@dataclass(frozen=True)
class LayerScope:
    """一个观测点下的唯一标定作用域。purpose=None 表示标准平铺作用域。"""

    waypoint: str
    purpose: str | None = None


@dataclass(frozen=True)
class LayerRef:
    """作用域内的标定层引用。"""

    scope: LayerScope
    name: str


@dataclass(frozen=True)
class LayerDraft:
    """待发布的标定层。"""

    ref: LayerRef
    model: HomographyModel
    anchor_z: float
    calibration_pose: RobotPose | None = None
    calibrated_at: str | None = None


@dataclass(frozen=True)
class StoredLayer:
    """已持久化的标定层。"""

    ref: LayerRef
    model: HomographyModel
    anchor_z: float
    calibration_pose: RobotPose
    calibrated_at: str
    revision_id: str
    content_sha256: str
    fingerprint: str

    @property
    def reprojection_error(self) -> float:
        return self.model.reprojection_error

    @property
    def error_excessive(self) -> bool:
        return self.reprojection_error > REPROJ_WARN_PX

    @property
    def point_count(self) -> int:
        return self.model.point_count


@dataclass(frozen=True)
class ScopeView:
    """一个用途层作用域的不可变聚合视图。"""

    scope: LayerScope
    purpose_label: str | None
    layers: tuple[StoredLayer, ...]
    default: StoredLayer | None

    def resolve(self, layer: str | None = None) -> StoredLayer:
        if layer is None:
            if self.default is None:
                raise LayerNotFoundError(f"标定作用域无默认层: {self.scope.waypoint}/{self.scope.purpose}")
            return self.default
        found = next((stored for stored in self.layers if stored.ref.name == layer), None)
        if found is None:
            raise LayerNotFoundError(f"标定层不存在: {self.scope.waypoint}/{self.scope.purpose}/{layer}")
        return found


@dataclass(frozen=True)
class WaypointView:
    """一个观测点下全部合法标定作用域的不可变聚合视图。"""

    waypoint: str
    scopes: tuple[ScopeView, ...]

    def scope(self, purpose: str | None = None) -> ScopeView:
        found = next((scope for scope in self.scopes if scope.scope.purpose == purpose), None)
        if found is None:
            raise InvalidLayerScopeError(f"观测点 {self.waypoint} 不支持用途 {purpose!r}")
        return found


@dataclass(frozen=True)
class CatalogView:
    """全部已持久化观测点的不可变聚合视图。"""

    waypoints: tuple[WaypointView, ...]

    def waypoint(self, name: str) -> WaypointView:
        found = next((waypoint for waypoint in self.waypoints if waypoint.waypoint == name), None)
        if found is None:
            raise LookupError(f"观测点没有标定目录: {name}")
        return found


class HomographyCatalog:
    """标定层目录 module；本地文件是唯一持久化实现。"""

    def __init__(
        self,
        root: Path | str = CALIB_DIR,
        *,
        on_change: Callable[[CatalogChange], None] | None = None,
    ) -> None:
        self._root = Path(root)
        self._on_change = on_change

    @property
    def root(self) -> Path:
        return self._root

    def inspect(self, waypoint: str) -> WaypointView:
        purposes = PURPOSES if waypoint in PURPOSE_WAYPOINTS else (None,)
        return WaypointView(waypoint, tuple(self._inspect_scope(LayerScope(waypoint, purpose)) for purpose in purposes))

    def inventory(self) -> CatalogView:
        if not self._root.is_dir():
            return CatalogView(())
        waypoints = tuple(self.inspect(path.name) for path in sorted(self._root.iterdir()) if path.is_dir())
        return CatalogView(waypoints)

    def publish(self, draft: LayerDraft) -> StoredLayer:
        self._validate_scope(draft.ref.scope)
        if draft.calibration_pose is None:
            raise ValueError("新格式 Homography 必须保存完整标定观察法兰位姿")
        pose = self._normalized_pose(draft.calibration_pose)
        calibrated_at = draft.calibrated_at or datetime.now().isoformat()
        revision_id = str(uuid4())
        content_sha256 = self._content_sha256(draft, pose)
        fingerprint = self._fingerprint(draft.ref, revision_id, content_sha256)
        layer = StoredLayer(
            ref=draft.ref,
            model=draft.model,
            anchor_z=draft.anchor_z,
            calibration_pose=pose,
            calibrated_at=calibrated_at,
            revision_id=revision_id,
            content_sha256=content_sha256,
            fingerprint=fingerprint,
        )
        path = self._layer_path(draft.ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "schema_version": HOMOGRAPHY_SCHEMA_VERSION,
            "waypoint": draft.ref.scope.waypoint,
            "layer": draft.ref.name,
            "purpose": draft.ref.scope.purpose,
            "anchor_z": draft.anchor_z,
            "matrix": draft.model.matrix.tolist(),
            "calibrated_at": calibrated_at,
            "point_count": draft.model.point_count,
            "reprojection_error_px": round(draft.model.reprojection_error, 3),
            "calibration_pose": self._pose_dict(pose),
            "revision_id": revision_id,
            "content_sha256": content_sha256,
            "fingerprint": fingerprint,
        }
        self._atomic_write(path, data)
        if not layer.error_excessive:
            self._write_default(draft.ref.scope, draft.ref.name)
        else:
            self._clear_default_if_matches(draft.ref)
        self._notify(draft.ref.scope.waypoint, ChangeKind.RELOAD)
        return layer

    def choose_default(self, ref: LayerRef, *, force: bool = False) -> None:
        self._validate_scope(ref.scope)
        if not self._layer_path(ref).exists():
            raise LayerNotFoundError(f"标定层不存在: {self._scope_text(ref.scope)}/{ref.name}")
        layer = self._read_layer(ref, self._layer_path(ref))
        if layer is None:
            raise LayerNotFoundError(f"标定层格式无效: {self._scope_text(ref.scope)}/{ref.name}")
        if layer.error_excessive and not force:
            raise ValueError("该层重投影误差超限，必须二次确认后强制设为默认")
        self._write_default(ref.scope, ref.name)
        self._notify(ref.scope.waypoint, ChangeKind.RELOAD)

    def discard_layer(self, ref: LayerRef) -> bool:
        self._validate_scope(ref.scope)
        path = self._layer_path(ref)
        if not path.exists():
            return False
        path.unlink()
        self._repair_default_after_delete(ref)
        layer_dir = path.parent
        if ref.scope.purpose is not None and layer_dir.is_dir() and not any(layer_dir.iterdir()):
            layer_dir.rmdir()
        self._notify(ref.scope.waypoint, ChangeKind.RELOAD)
        return True

    def discard_waypoint(self, waypoint: str) -> None:
        path = self._root / waypoint
        if path.is_dir():
            shutil.rmtree(path)
        self._notify(waypoint, ChangeKind.REMOVE)

    def _inspect_scope(self, scope: LayerScope) -> ScopeView:
        layers: list[StoredLayer] = []
        layer_dir = self._layer_dir(scope)
        if layer_dir.is_dir():
            for path in sorted(layer_dir.glob("*.json")):
                if path.name == _META_FILE:
                    continue
                layer = self._read_layer(LayerRef(scope, path.stem), path)
                if layer is not None:
                    layers.append(layer)
        default_name = self._default_name(scope, layers=layers)
        default = next((layer for layer in layers if layer.ref.name == default_name), None)
        return ScopeView(
            scope=scope,
            purpose_label=PURPOSE_LABELS.get(scope.purpose) if scope.purpose else None,
            layers=tuple(layers),
            default=default,
        )

    def _read_layer(self, ref: LayerRef, path: Path) -> StoredLayer | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("schema_version") != HOMOGRAPHY_SCHEMA_VERSION or data.get("matrix") is None:
                return None
            revision_id = str(data["revision_id"])
            pose = self._pose_from_dict(data["calibration_pose"])
            model = HomographyModel.from_matrix(
                np.array(data["matrix"], dtype=np.float64),
                reprojection_error=data.get("reprojection_error_px", 99.0),
                point_count=data.get("point_count", 0),
            )
            draft = LayerDraft(ref=ref, model=model, anchor_z=float(data["anchor_z"]), calibration_pose=pose)
            content_sha256 = self._content_sha256(draft, pose)
            fingerprint = self._fingerprint(ref, revision_id, content_sha256)
            if data.get("content_sha256") != content_sha256 or data.get("fingerprint") != fingerprint:
                return None
            return StoredLayer(
                ref=ref,
                model=model,
                anchor_z=float(data["anchor_z"]),
                calibration_pose=pose,
                calibrated_at=data.get("calibrated_at", ""),
                revision_id=revision_id,
                content_sha256=content_sha256,
                fingerprint=fingerprint,
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def _default_name(self, scope: LayerScope, *, layers: list[StoredLayer] | None = None) -> str | None:
        if scope.purpose is None and scope.waypoint in PURPOSE_WAYPOINTS:
            return None
        meta = self._read_meta(scope.waypoint)
        if scope.purpose is None:
            name = meta.get("default_layer")
        else:
            name = meta.get("purpose_defaults", {}).get(scope.purpose)
        if name and self._layer_path(LayerRef(scope, name)).exists():
            return name
        return None

    def _inspect_layers_without_default(self, scope: LayerScope) -> tuple[StoredLayer, ...]:
        layers: list[StoredLayer] = []
        layer_dir = self._layer_dir(scope)
        if layer_dir.is_dir():
            for path in sorted(layer_dir.glob("*.json")):
                if path.name == _META_FILE:
                    continue
                layer = self._read_layer(LayerRef(scope, path.stem), path)
                if layer is not None:
                    layers.append(layer)
        return tuple(layers)

    def _write_default(self, scope: LayerScope, name: str) -> None:
        meta = self._read_meta(scope.waypoint)
        if scope.purpose is None:
            meta["default_layer"] = name
        else:
            meta.setdefault("purpose_defaults", {})[scope.purpose] = name
        self._write_meta(scope.waypoint, meta)

    def _repair_default_after_delete(self, ref: LayerRef) -> None:
        meta = self._read_meta(ref.scope.waypoint)
        changed = False
        if ref.scope.purpose is None and meta.get("default_layer") == ref.name:
            remaining = [
                layer for layer in self._inspect_layers_without_default(ref.scope) if not layer.error_excessive
            ]
            if remaining:
                meta["default_layer"] = remaining[0].ref.name
            else:
                meta.pop("default_layer", None)
            changed = True
        elif ref.scope.purpose is not None:
            defaults = meta.get("purpose_defaults", {})
            if defaults.get(ref.scope.purpose) == ref.name:
                remaining = [
                    layer for layer in self._inspect_layers_without_default(ref.scope) if not layer.error_excessive
                ]
                if remaining:
                    defaults[ref.scope.purpose] = remaining[0].ref.name
                else:
                    defaults.pop(ref.scope.purpose, None)
                if not defaults:
                    meta.pop("purpose_defaults", None)
                changed = True
        if changed:
            if meta:
                self._write_meta(ref.scope.waypoint, meta)
            else:
                self._meta_path(ref.scope.waypoint).unlink(missing_ok=True)

    def _clear_default_if_matches(self, ref: LayerRef) -> None:
        """同名重标变成告警层时，不能让旧的默认指针静默指向新告警内容。"""
        meta = self._read_meta(ref.scope.waypoint)
        changed = False
        if ref.scope.purpose is None and meta.get("default_layer") == ref.name:
            meta.pop("default_layer", None)
            changed = True
        elif ref.scope.purpose is not None:
            defaults = meta.get("purpose_defaults", {})
            if defaults.get(ref.scope.purpose) == ref.name:
                defaults.pop(ref.scope.purpose, None)
                if not defaults:
                    meta.pop("purpose_defaults", None)
                changed = True
        if changed:
            if meta:
                self._write_meta(ref.scope.waypoint, meta)
            else:
                self._meta_path(ref.scope.waypoint).unlink(missing_ok=True)

    def _validate_scope(self, scope: LayerScope) -> None:
        has_purposes = scope.waypoint in PURPOSE_WAYPOINTS
        if has_purposes and scope.purpose not in PURPOSES:
            raise InvalidLayerScopeError(f"观测点 {scope.waypoint} 必须指定合法用途层")
        if not has_purposes and scope.purpose is not None:
            raise InvalidLayerScopeError(f"观测点 {scope.waypoint} 不支持用途层 {scope.purpose!r}")

    def _layer_dir(self, scope: LayerScope) -> Path:
        path = self._root / scope.waypoint
        return path / scope.purpose if scope.purpose is not None else path

    def _layer_path(self, ref: LayerRef) -> Path:
        return self._layer_dir(ref.scope) / f"{ref.name}.json"

    def _meta_path(self, waypoint: str) -> Path:
        return self._root / waypoint / _META_FILE

    def _read_meta(self, waypoint: str) -> dict:
        try:
            return json.loads(self._meta_path(waypoint).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return {}

    def _write_meta(self, waypoint: str, meta: dict) -> None:
        path = self._meta_path(waypoint)
        self._atomic_write(path, meta)

    @staticmethod
    def _atomic_write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _normalized_pose(pose: RobotPose) -> RobotPose:
        quaternion = normalize_quaternion(pose.quaternion)
        values = (pose.x, pose.y, pose.z, *quaternion)
        if not all(np.isfinite(value) for value in values):
            raise ValueError("标定观察法兰位姿必须全部为有限数")
        return RobotPose(pose.x, pose.y, pose.z, *quaternion)

    @staticmethod
    def _pose_dict(pose: RobotPose) -> dict[str, float]:
        return {name: float(getattr(pose, name)) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}

    @classmethod
    def _pose_from_dict(cls, data: dict) -> RobotPose:
        return cls._normalized_pose(
            RobotPose(**{name: float(data[name]) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")})
        )

    @classmethod
    def _content_sha256(cls, draft: LayerDraft, pose: RobotPose) -> str:
        content = {
            "matrix": np.asarray(draft.model.matrix, dtype=np.float64).tolist(),
            "anchor_z": float(draft.anchor_z),
            "calibration_pose": cls._pose_dict(pose),
        }
        encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _fingerprint(ref: LayerRef, revision_id: str, content_sha256: str) -> str:
        identity = {
            "waypoint": ref.scope.waypoint,
            "purpose": ref.scope.purpose,
            "layer": ref.name,
            "revision_id": revision_id,
            "content_sha256": content_sha256,
        }
        encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _notify(self, waypoint: str, kind: ChangeKind) -> None:
        if self._on_change is not None:
            self._on_change(CatalogChange(waypoint, kind))

    @staticmethod
    def _scope_text(scope: LayerScope) -> str:
        return f"{scope.waypoint}/{scope.purpose}" if scope.purpose else scope.waypoint


__all__ = [
    "CALIB_DIR",
    "CatalogChange",
    "CatalogView",
    "ChangeKind",
    "DEFAULT_LAYER",
    "HOMOGRAPHY_SCHEMA_VERSION",
    "PURPOSE_LABELS",
    "PURPOSE_TRAY_BLOCK_TOP",
    "PURPOSE_TRAY_FLOOR",
    "PURPOSE_WAYPOINTS",
    "PURPOSES",
    "REPROJ_WARN_PX",
    "HomographyCatalog",
    "InvalidLayerScopeError",
    "LayerDraft",
    "LayerNotFoundError",
    "LayerRef",
    "LayerScope",
    "ScopeView",
    "StoredLayer",
    "WaypointView",
]
