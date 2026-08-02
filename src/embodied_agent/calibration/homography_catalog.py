"""标定层目录：统一 Homography 标定层的存取、作用域、默认层与热更新生命周期。"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

import numpy as np

from embodied_agent.vision.opencv.homography import HomographyModel

CALIB_DIR = Path("data/calibration/homography")
DEFAULT_LAYER = "default"
REPROJ_WARN_PX = 3.0
_META_FILE = "_meta.json"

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
    calibration_pose: tuple[float, float] | None = None
    calibrated_at: str | None = None


@dataclass(frozen=True)
class StoredLayer:
    """已持久化的标定层。"""

    ref: LayerRef
    model: HomographyModel
    anchor_z: float
    calibration_pose: tuple[float, float] | None
    calibrated_at: str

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
        self._migrate_legacy()
        purposes = PURPOSES if waypoint in PURPOSE_WAYPOINTS else (None,)
        return WaypointView(waypoint, tuple(self._inspect_scope(LayerScope(waypoint, purpose)) for purpose in purposes))

    def inventory(self) -> CatalogView:
        self._migrate_legacy()
        if not self._root.is_dir():
            return CatalogView(())
        waypoints = tuple(self.inspect(path.name) for path in sorted(self._root.iterdir()) if path.is_dir())
        return CatalogView(waypoints)

    def publish(self, draft: LayerDraft) -> StoredLayer:
        self._validate_scope(draft.ref.scope)
        self._migrate_legacy()
        calibrated_at = draft.calibrated_at or datetime.now().isoformat()
        layer = StoredLayer(
            ref=draft.ref,
            model=draft.model,
            anchor_z=draft.anchor_z,
            calibration_pose=draft.calibration_pose,
            calibrated_at=calibrated_at,
        )
        path = self._layer_path(draft.ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "waypoint": draft.ref.scope.waypoint,
            "layer": draft.ref.name,
            "purpose": draft.ref.scope.purpose,
            "anchor_z": draft.anchor_z,
            "matrix": draft.model.matrix.tolist(),
            "calibrated_at": calibrated_at,
            "point_count": draft.model.point_count,
            "reprojection_error_px": round(draft.model.reprojection_error, 3),
            "calibration_pose": list(draft.calibration_pose) if draft.calibration_pose else None,
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if self._default_name(draft.ref.scope) is None:
            self._write_default(draft.ref.scope, draft.ref.name)
        self._notify(draft.ref.scope.waypoint, ChangeKind.RELOAD)
        return layer

    def choose_default(self, ref: LayerRef) -> None:
        self._validate_scope(ref.scope)
        self._migrate_legacy()
        if not self._layer_path(ref).exists():
            raise LayerNotFoundError(f"标定层不存在: {self._scope_text(ref.scope)}/{ref.name}")
        self._write_default(ref.scope, ref.name)
        self._notify(ref.scope.waypoint, ChangeKind.RELOAD)

    def discard_layer(self, ref: LayerRef) -> bool:
        self._validate_scope(ref.scope)
        self._migrate_legacy()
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
        self._migrate_legacy()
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
            if data.get("matrix") is None:
                return None
            model = HomographyModel.from_matrix(
                np.array(data["matrix"], dtype=np.float64),
                reprojection_error=data.get("reprojection_error_px", 99.0),
                point_count=data.get("point_count", 0),
            )
            pose = data.get("calibration_pose")
            return StoredLayer(
                ref=ref,
                model=model,
                anchor_z=float(data.get("anchor_z", data.get("height", 0.0))),
                calibration_pose=tuple(pose) if pose else None,
                calibrated_at=data.get("calibrated_at", ""),
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def _migrate_legacy(self) -> None:
        if not self._root.exists():
            return
        for path in self._root.glob("*.json"):
            target_dir = self._root / path.stem
            target_dir.mkdir(parents=True, exist_ok=True)
            path.replace(target_dir / f"{DEFAULT_LAYER}.json")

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
        available = layers if layers is not None else list(self._inspect_layers_without_default(scope))
        return available[0].ref.name if available else None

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
            remaining = self._inspect_layers_without_default(ref.scope)
            if remaining:
                meta["default_layer"] = remaining[0].ref.name
            else:
                meta.pop("default_layer", None)
            changed = True
        elif ref.scope.purpose is not None:
            defaults = meta.get("purpose_defaults", {})
            if defaults.get(ref.scope.purpose) == ref.name:
                remaining = self._inspect_layers_without_default(ref.scope)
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
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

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
