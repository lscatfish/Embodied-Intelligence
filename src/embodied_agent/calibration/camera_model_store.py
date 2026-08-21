"""全局相机模型持久化：单文件存取、内容指纹与「写入即通知」生命周期。

一次多高度标定会话的全部产物（模型 + 平面存档）落在
``runtime_config/calibration/camera_model.json`` 一个文件里：模型重标或
平面存档变化都产生新 revision_id 与新指纹——放置校正样本与补偿经验
经指纹比对自动失效（诚实清零，不折算迁移，#590 spec）。

订阅机制与 HomographyCatalog 同款（issue #401）：任何写入路径持久化完成
后广播给全部订阅者，单订阅者异常不阻断；订阅注册集中在 cli 组合根。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from uuid import uuid4

from embodied_agent.atomic_io import write_json
from embodied_agent.vision.opencv.camera_model import GlobalCameraModel
from robot_protocol.pose import normalize_quaternion

CAMERA_MODEL_FILE = Path("runtime_config/calibration/camera_model.json")
CAMERA_MODEL_SCHEMA_VERSION = 1

_log = logging.getLogger(__name__)


class ChangeKind(Enum):
    """模型变更后的运行时动作。"""

    RELOAD = "reload"
    REMOVE = "remove"


@dataclass(frozen=True)
class CameraModelChange:
    """已完成持久化的模型变更。"""

    kind: ChangeKind


@dataclass(frozen=True)
class PlaneArchives:
    """标定会话产出的平面存档（接触高度：杯尖触到该平面时的法兰 Z，米）。

    两数覆盖全部业务消费面：槽底（找槽解算与放置深度基准）、台面
    （块高 = 块顶检测 Z − 台面）；任意块顶不存档——每帧照片自行估高。
    字段本可空（issue #649）：模块 1 发布相机模型时平面未标定，两字段为 None；
    模块 2 平面标定完成后经 update_plane_archives 写入。
    """

    slot_floor_touch_z: float | None = None
    table_touch_z: float | None = None

    def to_dict(self) -> dict | None:
        """两字段皆 None（平面未标定）→ None，落盘为 null；否则输出两值。"""
        if self.slot_floor_touch_z is None and self.table_touch_z is None:
            return None
        return {
            "slot_floor_touch_z": float(self.slot_floor_touch_z),
            "table_touch_z": float(self.table_touch_z),
        }


@dataclass(frozen=True)
class StoredCameraModel:
    """已持久化的全局相机模型 + 平面存档（平面未标定时为 None）。"""

    model: GlobalCameraModel
    plane_archives: PlaneArchives | None
    calibrated_at: str
    revision_id: str
    content_sha256: str
    fingerprint: str


class CameraModelStore:
    """全局相机模型 store；单文件本地持久化是唯一实现。"""

    def __init__(
        self,
        path: Path | str = CAMERA_MODEL_FILE,
        *,
        on_change: Callable[[CameraModelChange], None] | None = None,
    ) -> None:
        self._path = Path(path)
        self._subscribers: list[Callable[[CameraModelChange], None]] = []
        if on_change is not None:
            self.add_subscriber(on_change)

    @property
    def path(self) -> Path:
        return self._path

    def add_subscriber(self, callback: Callable[[CameraModelChange], None]) -> None:
        """注册模型变更订阅者（组合根集中注册：vision 热更新/校正刷新/补偿刷新）。"""
        self._subscribers.append(callback)

    def remove_subscriber(self, callback: Callable[[CameraModelChange], None]) -> None:
        """注销订阅者；未注册的回调静默忽略。"""
        try:
            self._subscribers.remove(callback)
        except ValueError:
            pass

    def load(self) -> StoredCameraModel | None:
        """读取并校验模型文件；缺失/损坏/指纹不符返回 None（视为未标定）。"""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("schema_version") != CAMERA_MODEL_SCHEMA_VERSION:
                return None
            revision_id = str(data["revision_id"])
            model = GlobalCameraModel.from_dict(data["model"])
            plane_data = data.get("plane_archives")
            plane_archives = (
                None
                if plane_data is None
                else PlaneArchives(
                    slot_floor_touch_z=float(plane_data["slot_floor_touch_z"]),
                    table_touch_z=float(plane_data["table_touch_z"]),
                )
            )
            content_sha256 = self._content_sha256(model, plane_archives)
            fingerprint = self._fingerprint(revision_id, content_sha256)
            if data.get("content_sha256") != content_sha256 or data.get("fingerprint") != fingerprint:
                return None
            return StoredCameraModel(
                model=model,
                plane_archives=plane_archives,
                calibrated_at=data.get("calibrated_at", ""),
                revision_id=revision_id,
                content_sha256=content_sha256,
                fingerprint=fingerprint,
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def publish(
        self,
        model: GlobalCameraModel,
        *,
        plane_archives: PlaneArchives | None = None,
        calibrated_at: str | None = None,
    ) -> StoredCameraModel:
        """原子写入模型 + 平面存档，写完广播订阅者（热更新）。

        plane_archives 缺省（None）时平面存档落空值（模块 1 只发布相机模型、
        平面未标定；模块 2 完成后经 update_plane_archives 写入）。
        """
        archives_none = plane_archives is None
        if plane_archives is None:
            plane_archives = PlaneArchives()
        pose = model.reference_pose
        quaternion = normalize_quaternion(pose.quaternion)
        normalized = replace(
            model,
            reference_pose=replace(pose, qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3]),
        )
        timestamp = calibrated_at or datetime.now().isoformat()
        revision_id = str(uuid4())
        content_sha256 = self._content_sha256(normalized, plane_archives)
        fingerprint = self._fingerprint(revision_id, content_sha256)
        stored = StoredCameraModel(
            model=normalized,
            plane_archives=None if archives_none else plane_archives,
            calibrated_at=timestamp,
            revision_id=revision_id,
            content_sha256=content_sha256,
            fingerprint=fingerprint,
        )
        payload = {
            "schema_version": CAMERA_MODEL_SCHEMA_VERSION,
            "model": normalized.to_dict(),
            "plane_archives": plane_archives.to_dict(),
            "calibrated_at": timestamp,
            "revision_id": revision_id,
            "content_sha256": content_sha256,
            "fingerprint": fingerprint,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self._path, payload)
        self._notify(ChangeKind.RELOAD)
        return stored

    def update_plane_archives(
        self,
        plane_archives: PlaneArchives,
        *,
        calibrated_at: str | None = None,
    ) -> StoredCameraModel:
        """重写平面存档（模块 2 平面标定完成发布）：模型不变，新 revision_id，
        重算 content_sha256/fingerprint（平面存档变化 → 指纹变化 → 失效链触发一次），
        写盘并广播订阅者（热更新，沿 publish 既有通知机制）。

        相机模型未发布时抛 ValueError（调用方转业务错误）。
        """
        current = self.load()
        if current is None:
            raise ValueError("相机模型未发布，无法写入平面存档（请先完成相机模型标定）")
        timestamp = calibrated_at or current.calibrated_at
        revision_id = str(uuid4())
        content_sha256 = self._content_sha256(current.model, plane_archives)
        fingerprint = self._fingerprint(revision_id, content_sha256)
        stored = StoredCameraModel(
            model=current.model,
            plane_archives=plane_archives,
            calibrated_at=timestamp,
            revision_id=revision_id,
            content_sha256=content_sha256,
            fingerprint=fingerprint,
        )
        payload = {
            "schema_version": CAMERA_MODEL_SCHEMA_VERSION,
            "model": current.model.to_dict(),
            "plane_archives": plane_archives.to_dict(),
            "calibrated_at": timestamp,
            "revision_id": revision_id,
            "content_sha256": content_sha256,
            "fingerprint": fingerprint,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self._path, payload)
        self._notify(ChangeKind.RELOAD)
        return stored

    def discard(self) -> bool:
        """删除模型文件（整体失效）；文件不存在返回 False。"""
        if not self._path.exists():
            return False
        self._path.unlink()
        self._notify(ChangeKind.REMOVE)
        return True

    @staticmethod
    def _content_sha256(model: GlobalCameraModel, plane_archives: PlaneArchives | None) -> str:
        content = {
            "model": model.to_dict(),
            "plane_archives": plane_archives.to_dict() if plane_archives is not None else None,
        }
        encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _fingerprint(revision_id: str, content_sha256: str) -> str:
        identity = {
            "revision_id": revision_id,
            "content_sha256": content_sha256,
        }
        encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _notify(self, kind: ChangeKind) -> None:
        """逐个通知订阅者；单个订阅者异常不阻断其余订阅者与写入方。"""
        change = CameraModelChange(kind)
        for callback in tuple(self._subscribers):
            try:
                callback(change)
            except Exception:
                _log.exception("camera model store subscriber failed")


__all__ = [
    "CAMERA_MODEL_FILE",
    "CAMERA_MODEL_SCHEMA_VERSION",
    "CameraModelChange",
    "CameraModelStore",
    "ChangeKind",
    "PlaneArchives",
    "StoredCameraModel",
]
