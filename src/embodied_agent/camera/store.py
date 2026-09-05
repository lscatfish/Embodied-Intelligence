# SPDX-License-Identifier: Apache-2.0
"""全局相机模型持久化：单文件存取、内容指纹与「写入即通知」生命周期。

原属 `calibration/camera_model_store.py`，相机能力独立成模块时整体迁入
（issue #717）。**存档路径是约定、与代码位置解耦**：文件仍落
``runtime_config/calibration/camera_model.json``（规范 §2.3 存档兼容，
现场零迁移），不随本模块的代码位置变化。

一次多高度标定会话的全部产物（模型 + 平面存档）落在该文件里：模型重标或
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
from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.pose import normalize_quaternion

CAMERA_MODEL_FILE = Path("runtime_config/calibration/camera_model.json")
CAMERA_MODEL_SCHEMA_VERSION = 1

# v1 旧文件「无 cup_eccentricity_xy 键」哨兵（issue #658）：sha 校验据此走旧公式。
# issue #735 起杯尖偏心拆到独立工具标定 store（calibration/tool/），publish 停写该键
# ——新发布回到「无键」旧公式；读兼容保留：含键旧文件仍按含键公式校验（w 值忽略
# 不迁移，偏心一次性重测）。
# 少兼容删除时限（#818 同机制）：现场相机模型文件全部经新版重发布（不再含
# cup_eccentricity_xy 键）后删除，预计 2026 年秋季赛前复标后；届时本哨兵与 store.py
# 中全部双公式分支（load/_content_sha256）连同
# tests/embodied_agent/camera/test_camera_model_store.py 的两条字节级 golden 用例
# （含键/无键各一）一起删，只留无键公式。
_KEY_ABSENT = object()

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

    两数覆盖全部业务消费面：槽底（找槽解算与放置深度基准）、台面（多目块高
    的差分基准，issue #1332：height_m = top_contact_z_m − table_touch_z）；
    任意块顶不存档——块高只来自当前实例多目测量，不用存档值。
    字段本可空（issue #649）：模块 1 发布相机模型时平面未标定，两字段为 None；
    模块 2 平面标定完成后经 update_plane_archives 写入。

    revision（issue #1397）：每次平面存档保存（publish 携带/update_plane_archives）
    由 store 单调 +1——动作目标组装方据此校验支持平面未过期；旧档案（无
    revision 键）加载默认 0，下次保存起算。revision 由 store 覆写，调用方构造
    时可不传。
    """

    slot_floor_touch_z: float | None = None
    table_touch_z: float | None = None
    revision: int = 0

    def to_dict(self) -> dict | None:
        """两字段皆 None（平面未标定）→ None，落盘为 null；否则输出两值与 revision。"""
        if self.slot_floor_touch_z is None and self.table_touch_z is None:
            return None
        return {
            "slot_floor_touch_z": float(self.slot_floor_touch_z),
            "table_touch_z": float(self.table_touch_z),
            "revision": int(self.revision),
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


def effective_camera_model(stored: StoredCameraModel | None, *, distortion_apply: bool) -> StoredCameraModel | None:
    """运行时畸变开关（issue #670 期 1）唯一实现：关闭时返回零畸变等效模型 + 等效指纹。

    盘文件与原始存档不动；apply=True 原样返回（不包装指纹——零迁移冲击，历史经验
    不失效）；apply=False 返回 replace 副本：model.distortion=(0,0,0,0)，
    fingerprint=sha256({"base": 原指纹, "distortion_apply": False})（稳定 JSON、
    sort_keys）。content_sha256 保持原值（它校验的是盘文件原文，与等效视图无关）。

    各消费方一律复用本函数，禁止自行置零（backend 构造/load_all、放置指纹解析）。
    """
    if stored is None:
        return None
    if distortion_apply:
        return stored
    model = replace(stored.model, distortion=(0.0, 0.0, 0.0, 0.0))
    identity = {"base": stored.fingerprint, "distortion_apply": False}
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return replace(stored, model=model, fingerprint=fingerprint)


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
            # 顶层 JSON 非 dict（如数组/标量）是数据契约违例：与 schema_version 检查同族，
            # 属契约校验而非异常兜底——损坏即拒载，避免后续 .get 裸抛 AttributeError。
            if not isinstance(data, dict):
                return None
            if data.get("schema_version") != CAMERA_MODEL_SCHEMA_VERSION:
                return None
            revision_id = str(data["revision_id"])
            model = GlobalCameraModel.from_dict(data["model"])
            plane_data = data.get("plane_archives")
            # 旧档案（无 revision 键，issue #1397 前格式）加载默认 revision=0：
            # 内容 sha 按盘上形态对齐（旧式不含 revision 键，新式含）。
            include_plane_revision = plane_data is not None and "revision" in plane_data
            plane_archives = (
                None
                if plane_data is None
                else PlaneArchives(
                    slot_floor_touch_z=float(plane_data["slot_floor_touch_z"]),
                    table_touch_z=float(plane_data["table_touch_z"]),
                    revision=int(plane_data.get("revision", 0)),
                )
            )
            # 杯尖偏心键仅存于旧文件（issue #735 起停写，拆到独立工具标定 store）：
            # 读兼容仅此一处——按有无该键选择 sha 公式，值忽略不迁移（偏心一次性重测）
            # 少兼容删除时限：现场文件全部重发布（无键）后随 _KEY_ABSENT 哨兵同批删除。
            ecc_raw = data.get("cup_eccentricity_xy", _KEY_ABSENT)
            content_sha256 = self._content_sha256(
                model, plane_archives, ecc_raw, include_plane_revision=include_plane_revision
            )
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
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, IndexError):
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
        杯尖偏心（issue #735）不再随模型发布——领域上属工具标定，独立落
        calibration/tool/ 的 store（失效链经指纹第三键 cup_eccentricity 触发）。
        """
        archives_none = plane_archives is None
        if plane_archives is None:
            plane_archives = PlaneArchives()
        else:
            # revision 单调 +1（#1397）：以当前存档（旧档案无 revision 计 0）为基准，
            # 每次平面保存（publish 携带/update_plane_archives）都推进，调用方不覆写。
            plane_archives = replace(plane_archives, revision=self._next_plane_revision(self.load()))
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
        plane_archives = replace(plane_archives, revision=self._next_plane_revision(current))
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
    def _next_plane_revision(current: StoredCameraModel | None) -> int:
        """平面存档下一单调 revision（#1397）：当前存档有平面则 +1，否则（无存档/
        平面未标定，旧档案无 revision 键加载默认 0）从 1 起算。publish 携带与
        update_plane_archives 共用（一次性读盘，避免两处重复计算）。"""
        previous = current.plane_archives.revision if current is not None and current.plane_archives is not None else 0
        return previous + 1

    @staticmethod
    def _content_sha256(
        model: GlobalCameraModel,
        plane_archives: PlaneArchives | None,
        cup_eccentricity_xy: tuple[float, float] | None | object = _KEY_ABSENT,
        *,
        include_plane_revision: bool = True,
    ) -> str:
        # cup_eccentricity_xy=_KEY_ABSENT（无键文件）按无键公式——issue #735 起新发布
        # 均为无键；含键仅余旧文件读兼容（值不参与模型语义，见文件头哨兵注释删除时限）。
        # include_plane_revision（issue #1397）：新式平面存档键含 revision；旧文件
        # （键缺省 0）按旧式内容形态校验，避免升版后旧文件指纹不符被拒载。
        plain = plane_archives.to_dict() if plane_archives is not None else None
        if plain is not None and not include_plane_revision:
            plain = {key: value for key, value in plain.items() if key != "revision"}
        content = {
            "model": model.to_dict(),
            "plane_archives": plain,
        }
        if cup_eccentricity_xy is not _KEY_ABSENT:
            content["cup_eccentricity_xy"] = (
                None if cup_eccentricity_xy is None else [float(cup_eccentricity_xy[0]), float(cup_eccentricity_xy[1])]  # type: ignore[index]
            )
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


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# calibration/camera_model.json 的校验知识归属本模块（owner），runtime_config 只认契约。
# 缺失 = 未标定（合法）：create_default=None 只校验不补建；语义与文案逐位保持（#590）。


def _validate_camera_model_file(path: Path) -> None:
    """全局相机模型文件（#590）：不存在 = 未标定（合法），存在则必须可通过指纹校验。"""
    if not path.exists():
        return
    if CameraModelStore(path).load() is None:
        raise RuntimeConfigError(f"全局相机模型文件无效（指纹不符或格式损坏）: {path}")


CAMERA_MODEL_CONFIG_ITEM = RuntimeConfigItem(
    key="calibration/camera_model.json",
    kind="file",
    create_default=None,
    validate=_validate_camera_model_file,
)


__all__ = [
    "CAMERA_MODEL_CONFIG_ITEM",
    "CAMERA_MODEL_FILE",
    "CAMERA_MODEL_SCHEMA_VERSION",
    "CameraModelChange",
    "CameraModelStore",
    "ChangeKind",
    "PlaneArchives",
    "StoredCameraModel",
    "effective_camera_model",
]
