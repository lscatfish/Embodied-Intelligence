# SPDX-License-Identifier: Apache-2.0
"""放置专用六自由度刚体校正：数学真值、样本与原子持久化。

刚体校正的施加数学（`RigidCorrection`/`apply_correction`/`IDENTITY_QUATERNION`）
唯一实现地在 `robot_protocol.compensation_math`（issue #679 下沉，全仓消费方
直连底座，本模块不转发）；本模块保留样本（PlacementSample）、持久化
（PlacementCorrectionStore）、均值/相对求解（mean_correction/
relative_correction，`RigidCorrection` 仅内部消费 import）与指纹解析。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np

from embodied_agent.atomic_io import (
    clear_session_marker,
    read_session_marker,
    write_json,
    write_json_verified,
    write_session_marker,
)
from embodied_agent.camera.store import effective_camera_model
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.compensation_math import RigidCorrection  # 内部消费：样本/均值求解的类型与构造
from robot_protocol.pose import (
    RobotPose,
    normalize_quaternion,
    quaternion_inverse,
    quaternion_multiply,
    rotate_vector,
)

SCHEMA_VERSION = 1
DEFAULT_CALIBRATION_ROOT = Path("runtime_config/calibration")


def relative_correction(raw: RobotPose, actual: RobotPose) -> RigidCorrection:
    """计算 ``ΔT = inverse(T_raw) * T_actual``。"""
    inverse = quaternion_inverse(raw.quaternion)
    delta_base = (actual.x - raw.x, actual.y - raw.y, actual.z - raw.z)
    translation = rotate_vector(inverse, delta_base)
    quaternion = quaternion_multiply(inverse, actual.quaternion)
    return RigidCorrection(translation, quaternion)


def mean_correction(corrections: list[RigidCorrection]) -> RigidCorrection:
    """平移算术平均、旋转 Markley 等权平均；空集返回单位修正。"""
    if not corrections:
        return RigidCorrection()
    translations = np.asarray([correction.translation for correction in corrections], dtype=np.float64)
    quaternions = np.asarray([correction.quaternion for correction in corrections], dtype=np.float64)
    if not np.isfinite(translations).all() or not np.isfinite(quaternions).all():
        raise ValueError("校正样本必须全部为有限数")
    accumulator = sum(np.outer(quaternion, quaternion) for quaternion in quaternions)
    try:
        _eigenvalues, eigenvectors = np.linalg.eigh(accumulator)
    except np.linalg.LinAlgError as exc:
        raise ValueError("Markley 四元数平均失败") from exc
    quaternion = normalize_quaternion(tuple(float(value) for value in eigenvectors[:, -1]))
    translation = tuple(float(value) for value in translations.mean(axis=0))
    return RigidCorrection(translation, quaternion)


@dataclass(frozen=True)
class PlacementSample:
    """一次已确认的端到端放置校正样本。"""

    id: str
    timestamp: str
    block_color: str
    tray_color: str
    layer_fingerprints: dict[str, str]
    raw_pose: RobotPose
    approach_pose: RobotPose
    actual_pose: RobotPose
    correction: RigidCorrection
    abnormal: bool
    active: bool
    forced: bool
    evidence: dict[str, Any]

    @classmethod
    def create(
        cls,
        *,
        block_color: str,
        tray_color: str,
        layer_fingerprints: dict[str, str],
        raw_pose: RobotPose,
        approach_pose: RobotPose,
        actual_pose: RobotPose,
        correction: RigidCorrection,
        abnormal: bool,
        active: bool,
        evidence: dict[str, Any],
        forced: bool = False,
    ) -> PlacementSample:
        return cls(
            id=str(uuid4()),
            timestamp=datetime.now().astimezone().isoformat(timespec="seconds"),
            block_color=block_color,
            tray_color=tray_color,
            layer_fingerprints=dict(layer_fingerprints),
            raw_pose=raw_pose,
            approach_pose=approach_pose,
            actual_pose=actual_pose,
            correction=correction,
            abnormal=abnormal,
            active=active,
            forced=forced,
            evidence=dict(evidence),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "timestamp": self.timestamp,
            "block_color": self.block_color,
            "tray_color": self.tray_color,
            "layer_fingerprints": self.layer_fingerprints,
            "raw_pose": self.raw_pose.to_dict(),
            "approach_pose": self.approach_pose.to_dict(),
            "actual_pose": self.actual_pose.to_dict(),
            "correction": {
                "translation_m": list(self.correction.translation),
                "quaternion": list(self.correction.quaternion),
            },
            "status": {"abnormal": self.abnormal, "active": self.active, "forced": self.forced},
            "evidence": self.evidence,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlacementSample:
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("不支持的放置校正样本格式")
        correction = data["correction"]
        status = data["status"]
        return cls(
            id=str(data["id"]),
            timestamp=str(data["timestamp"]),
            block_color=str(data["block_color"]),
            tray_color=str(data["tray_color"]),
            layer_fingerprints={str(key): str(value) for key, value in data["layer_fingerprints"].items()},
            raw_pose=RobotPose.from_dict(data["raw_pose"]),
            approach_pose=RobotPose.from_dict(data["approach_pose"]),
            actual_pose=RobotPose.from_dict(data["actual_pose"]),
            correction=RigidCorrection(tuple(correction["translation_m"]), tuple(correction["quaternion"])),
            abnormal=bool(status["abnormal"]),
            active=bool(status["active"]),
            forced=bool(status.get("forced", False)),
            evidence=dict(data.get("evidence", {})),
        )


def _jsonable(value: Any) -> Any:
    """递归把非 JSON 原生类型规范化为可序列化形式（元组→列表、字典键→字符串），保证写后回读一致。"""
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return value


class PlacementCorrectionStore:
    """以独立 UUID 文件持久化样本；全局校正始终从有效样本派生。"""

    def __init__(self, calibration_root: Path | str = DEFAULT_CALIBRATION_ROOT) -> None:
        self.root = Path(calibration_root) / "placement_correction"
        self.samples_dir = self.root / "samples"
        self.evidence_dir = self.root / "evidence"
        self.settings_path = self.root / "settings.json"
        self.session_marker_path = self.root / "session.json"
        self.place_height_path = self.root / "place_height.json"
        self.migration_audit_path = self.root / "migration.json"
        self.migration_journal_path = self.root / "migration_journal.json"

    # ─── 放置高度偏移（ADR 0013：ΔT_mean 退出后唯一保留的独立 Z 通道） ───

    def save_place_height_offset(self, offset_m: float) -> None:
        """落盘放置高度偏移（米，世界系，正 = 抬高）；写后校验。"""
        if not math.isfinite(offset_m):
            raise ValueError("放置高度偏移必须是有限数")
        write_json_verified(
            self.place_height_path,
            {"schema_version": SCHEMA_VERSION, "height_offset_m": float(offset_m)},
            error_message="放置高度偏移写后校验失败",
        )

    def load_place_height_offset(self) -> float:
        """读取放置高度偏移；未设置返回 0.0。"""
        if not self.place_height_path.exists():
            return 0.0
        data = json.loads(self.place_height_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("不支持的放置高度偏移格式")
        return float(data["height_offset_m"])

    def save_migration_audit(self, audit: dict[str, Any]) -> None:
        """落盘 ΔT_mean 折算迁移审计（issue #331，ADR 0013）。"""
        write_json(
            self.migration_audit_path,
            {"schema_version": SCHEMA_VERSION, "migrated_at": datetime.now().isoformat(), **audit},
        )

    def load_migration_generation(self) -> dict[str, str] | None:
        """读取已迁移代际——上次迁移完成时刻的标定指纹（issue #1046）。

        迁移一次性边界的判定锚点：当前指纹与代际一致 = 世界仍是迁移后世界，
        新采调试样本（ADR 0013 后人工校正页定位调试工具）不再折算进生产通道；
        指纹变化（重测垂直度/相机模型/杯尖偏心）则与代际不一致，走既有判据
        （旧代际样本已按失效链自动作废）。未迁移或旧审计（#1046 之前格式）
        无代际字段返回 None。
        """
        if not self.migration_audit_path.exists():
            return None
        data = json.loads(self.migration_audit_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("不支持的迁移审计格式")
        fingerprints = data.get("new_fingerprints")
        if not isinstance(fingerprints, dict):
            return None
        return {str(key): str(value) for key, value in fingerprints.items()}

    def save_sample(self, sample: PlacementSample) -> None:
        path = self.samples_dir / f"{sample.id}.json"
        payload = _jsonable(sample.to_dict())
        write_json(path, payload)
        restored = PlacementSample.from_dict(json.loads(path.read_text(encoding="utf-8")))
        if restored.to_dict() != payload:
            raise OSError(f"放置校正样本写后校验失败: {sample.id}")

    def load_samples(self) -> list[PlacementSample]:
        if not self.samples_dir.is_dir():
            return []
        samples = []
        for path in sorted(self.samples_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            samples.append(PlacementSample.from_dict(data))
        return sorted(samples, key=lambda sample: (sample.timestamp, sample.id))

    def replace_sample(self, sample: PlacementSample) -> None:
        path = self.samples_dir / f"{sample.id}.json"
        if not path.exists():
            raise KeyError(f"放置校正样本不存在: {sample.id}")
        self.save_sample(sample)

    def delete_sample(self, sample_id: str) -> bool:
        self._validate_sample_id(sample_id)
        path = self.samples_dir / f"{sample_id}.json"
        if not path.exists():
            self.delete_evidence(sample_id)
            return False
        path.unlink()
        self.delete_evidence(sample_id)
        return True

    def delete_evidence(self, sample_id: str) -> None:
        """删除样本绑定的机制证据；UUID 仅作为固定文件名前缀，不参与路径拼接。"""
        self._validate_sample_id(sample_id)
        if self.evidence_dir.is_dir():
            for path in self.evidence_dir.glob(f"{sample_id}_*"):
                if path.is_file():
                    path.unlink()

    @staticmethod
    def _validate_sample_id(sample_id: str) -> None:
        try:
            if str(UUID(sample_id)) != sample_id:
                raise ValueError
        except (ValueError, AttributeError) as exc:
            raise ValueError("放置校正样本 ID 必须是规范 UUID") from exc

    def current_correction(self, layer_fingerprints: dict[str, str]) -> RigidCorrection:
        active = [
            sample.correction
            for sample in self.load_samples()
            if sample.active and sample.layer_fingerprints == layer_fingerprints
        ]
        return mean_correction(active)

    def save_settings(self, *, approach_margin_mm: float) -> None:
        if approach_margin_mm < 0.5 or approach_margin_mm > 10.0 or approach_margin_mm * 2 % 1 > 1e-9:
            raise ValueError("微调起始余量必须为 0.5～10.0 mm，步进 0.5 mm")
        write_json(
            self.settings_path,
            {"schema_version": SCHEMA_VERSION, "approach_margin_mm": float(approach_margin_mm)},
        )

    def load_settings(self) -> dict[str, float]:
        if not self.settings_path.exists():
            return {"approach_margin_mm": 2.0}
        data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("不支持的放置校正设置格式")
        return {"approach_margin_mm": float(data["approach_margin_mm"])}

    def save_session_marker(self, session: dict[str, Any]) -> None:
        """记录尚未安全结束的运动会话；仅用于重启后提示人工恢复，不自动续跑。"""
        write_session_marker(self.session_marker_path, session, schema_version=SCHEMA_VERSION)

    def load_session_marker(self) -> dict[str, Any] | None:
        return read_session_marker(
            self.session_marker_path,
            schema_version=SCHEMA_VERSION,
            error_message="不支持的放置校正会话标记格式",
        )

    def clear_session_marker(self) -> None:
        clear_session_marker(self.session_marker_path)


def resolve_calibration_fingerprints(
    camera_model_store,
    *,
    verticality_fingerprint: str | None = None,
    cup_eccentricity_fingerprint: str | None = None,
    distortion_apply: bool = True,
) -> dict[str, str]:
    """当前基础标定指纹统一解析入口（#590：全局相机模型单指纹）。

    放置校正、自动补偿与 place-verify 共用同一口径；模型未标定抛 LookupError
    由调用方映射为各自的业务错误。字段名 layer_fingerprints 为历史沿用——
    内容现为 {camera_model, verticality?, cup_eccentricity?}，旧三层指纹样本自动
    失效（诚实清零）。
    verticality_fingerprint（issue #268）：垂直度标定内容指纹，仅在已标定时并入——
    重测垂直度 → 指纹变化 → 下游 ΔT_mean 样本与补偿经验自动失效（防双重计数）。
    cup_eccentricity_fingerprint（issue #735）：杯尖偏心 w 的内容指纹（独立工具
    标定 store 即时计算），仅在已测量时并入——w 重测/置零/删除 → 指纹变化 →
    下游样本与经验自动失效（ADR 0023「重测变化即失效链触发」语义从相机模型
    指纹里拆出、粒度细化到 w 自身；相机模型重标不再连带作废 w）。
    distortion_apply（issue #670 期 1）：运行时畸变开关，False 时 camera_model
    指纹取 effective_camera_model 等效指纹——开关翻转 + 重启 → 指纹变 → 既有经验
    按失效语义自动作废（诚实清零，不折算）。
    """
    stored = camera_model_store.load()
    if stored is None:
        raise LookupError("全局相机模型未标定，请先完成多高度标定")
    effective = effective_camera_model(stored, distortion_apply=distortion_apply)
    fingerprints = {"camera_model": effective.fingerprint}
    if verticality_fingerprint is not None:
        fingerprints["verticality"] = verticality_fingerprint
    if cup_eccentricity_fingerprint is not None:
        fingerprints["cup_eccentricity"] = cup_eccentricity_fingerprint
    return fingerprints


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# calibration/placement_correction 目录的补建/校验知识归属本模块（owner），
# runtime_config 只认契约。校验语义自 runtime_config 搬回（#813），文案逐位保持：
# ``path`` 为 placement_correction 目录（= PlacementCorrectionStore(path.parent).root）。


def _create_placement_correction_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _validate_placement_correction(path: Path) -> None:
    """放置校正数据完整性：设置/会话标记/样本 UUID 与文件名一致/证据哈希链。"""
    store = PlacementCorrectionStore(path.parent)
    try:
        settings = store.load_settings()
        margin = settings["approach_margin_mm"]
        if margin < 0.5 or margin > 10.0 or margin * 2 % 1 > 1e-9:
            raise ValueError("微调起始余量越界")
        store.load_session_marker()
        samples = store.load_samples()
        for sample in samples:
            if str(UUID(sample.id)) != sample.id:
                raise ValueError("样本 ID 不是规范 UUID")
        actual_sample_ids = {path.stem for path in store.samples_dir.glob("*.json")}
        if actual_sample_ids != {sample.id for sample in samples}:
            raise ValueError("样本 ID 与文件名不一致")
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeConfigError(f"放置校正数据格式无效: {store.root}") from exc

    root = store.root.resolve()
    for sample in samples:
        for kind in ("block", "tray"):
            binding = sample.evidence.get(kind)
            if not isinstance(binding, dict):
                raise RuntimeConfigError(f"放置校正证据绑定缺失: {sample.id}/{kind}")
            relative = Path(str(binding.get("path", "")))
            expected_hash = binding.get("sha256")
            if relative.is_absolute() or ".." in relative.parts or not isinstance(expected_hash, str):
                raise RuntimeConfigError(f"放置校正证据绑定无效: {sample.id}/{kind}")
            target = (store.root / relative).resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise RuntimeConfigError(f"放置校正证据路径越界: {sample.id}/{kind}") from exc
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected_hash:
                raise RuntimeConfigError(f"放置校正证据文件或哈希无效: {sample.id}/{kind}")


PLACEMENT_CORRECTION_CONFIG_ITEM = RuntimeConfigItem(
    key="calibration/placement_correction",
    kind="dir",
    create_default=_create_placement_correction_dir,
    validate=_validate_placement_correction,
)


__all__ = [
    "DEFAULT_CALIBRATION_ROOT",
    "PLACEMENT_CORRECTION_CONFIG_ITEM",
    "PlacementCorrectionStore",
    "PlacementSample",
    "mean_correction",
    "relative_correction",
    "resolve_calibration_fingerprints",
]
