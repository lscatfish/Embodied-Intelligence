"""放置专用六自由度刚体校正：数学真值、样本与原子持久化。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np

from embodied_agent.atomic_io import write_json, write_json_verified
from embodied_agent.robot.pose import RobotPose

SCHEMA_VERSION = 1
DEFAULT_CALIBRATION_ROOT = Path("runtime_config/calibration")
IDENTITY_QUATERNION = (1.0, 0.0, 0.0, 0.0)


def normalize_quaternion(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """归一化并规范四元数符号，使持久化结果稳定为 ``qw >= 0``。"""
    values = np.asarray(quaternion, dtype=np.float64)
    if values.shape != (4,) or not np.isfinite(values).all():
        raise ValueError("四元数必须是四个有限数")
    norm = float(np.linalg.norm(values))
    if norm <= 1e-12:
        raise ValueError("四元数范数必须大于零")
    values /= norm
    if values[0] < 0.0:
        values = -values
    return tuple(float(value) for value in values)


def quaternion_angle_deg(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> float:
    """返回两个旋转的整体夹角（度），对 ``q/-q`` 不敏感。"""
    q1 = np.asarray(normalize_quaternion(first))
    q2 = np.asarray(normalize_quaternion(second))
    dot = float(np.clip(abs(np.dot(q1, q2)), -1.0, 1.0))
    return math.degrees(2.0 * math.acos(dot))


def _quaternion_multiply(
    first: tuple[float, float, float, float], second: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    aw, ax, ay, az = first
    bw, bx, by, bz = second
    return normalize_quaternion(
        (
            aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
        )
    )


def _quaternion_inverse(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    qw, qx, qy, qz = normalize_quaternion(quaternion)
    return normalize_quaternion((qw, -qx, -qy, -qz))


def _rotate_vector(
    quaternion: tuple[float, float, float, float], vector: tuple[float, float, float]
) -> tuple[float, float, float]:
    qw, qx, qy, qz = normalize_quaternion(quaternion)
    matrix = np.array(
        [
            [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
            [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
            [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)],
        ],
        dtype=np.float64,
    )
    result = matrix @ np.asarray(vector, dtype=np.float64)
    return tuple(float(value) for value in result)


@dataclass(frozen=True)
class RigidCorrection:
    """法兰局部坐标系中的刚体修正，平移单位为米。"""

    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    quaternion: tuple[float, float, float, float] = IDENTITY_QUATERNION

    def __post_init__(self) -> None:
        translation = tuple(float(value) for value in self.translation)
        if len(translation) != 3 or not all(math.isfinite(value) for value in translation):
            raise ValueError("平移必须是三个有限数")
        object.__setattr__(self, "translation", translation)
        object.__setattr__(self, "quaternion", normalize_quaternion(self.quaternion))

    @property
    def distance_m(self) -> float:
        return math.sqrt(sum(value * value for value in self.translation))

    @property
    def angle_deg(self) -> float:
        return quaternion_angle_deg(self.quaternion, IDENTITY_QUATERNION)


def apply_correction(raw: RobotPose, correction: RigidCorrection) -> RobotPose:
    """计算 ``T_final = T_raw * ΔT``。"""
    rotated = _rotate_vector(raw.quaternion, correction.translation)
    quaternion = _quaternion_multiply(raw.quaternion, correction.quaternion)
    return RobotPose(
        x=raw.x + rotated[0],
        y=raw.y + rotated[1],
        z=raw.z + rotated[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


def relative_correction(raw: RobotPose, actual: RobotPose) -> RigidCorrection:
    """计算 ``ΔT = inverse(T_raw) * T_actual``。"""
    inverse = _quaternion_inverse(raw.quaternion)
    delta_base = (actual.x - raw.x, actual.y - raw.y, actual.z - raw.z)
    translation = _rotate_vector(inverse, delta_base)
    quaternion = _quaternion_multiply(inverse, actual.quaternion)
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


def _pose_to_dict(pose: RobotPose) -> dict[str, float]:
    return {name: float(getattr(pose, name)) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}


def _pose_from_dict(data: dict[str, Any]) -> RobotPose:
    return RobotPose(**{name: float(data[name]) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")})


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
            "raw_pose": _pose_to_dict(self.raw_pose),
            "approach_pose": _pose_to_dict(self.approach_pose),
            "actual_pose": _pose_to_dict(self.actual_pose),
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
            raw_pose=_pose_from_dict(data["raw_pose"]),
            approach_pose=_pose_from_dict(data["approach_pose"]),
            actual_pose=_pose_from_dict(data["actual_pose"]),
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
        write_json(
            self.session_marker_path,
            {"schema_version": SCHEMA_VERSION, "session": dict(session)},
        )

    def load_session_marker(self) -> dict[str, Any] | None:
        if not self.session_marker_path.exists():
            return None
        data = json.loads(self.session_marker_path.read_text(encoding="utf-8"))
        if data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("session"), dict):
            raise ValueError("不支持的放置校正会话标记格式")
        return dict(data["session"])

    def clear_session_marker(self) -> None:
        self.session_marker_path.unlink(missing_ok=True)


def quaternion_inverse(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """四元数逆（共轭，输入已归一化语义）。公开 API，供同包模块复用。"""
    return _quaternion_inverse(quaternion)


def rotate_vector(
    quaternion: tuple[float, float, float, float], vector: tuple[float, float, float]
) -> tuple[float, float, float]:
    """四元数旋转向量。公开 API，供同包模块复用。"""
    return _rotate_vector(quaternion, vector)


def resolve_layer_fingerprints(
    catalog,
    source_waypoint: str = "source_area_obs",
    target_waypoint: str = "target_area_obs",
    *,
    verticality_fingerprint: str | None = None,
) -> dict[str, str]:
    """三层默认标定指纹（源区默认层 + 托盘底板层 + 槽内物块顶层）统一解析入口。

    放置校正、自动补偿与 place-verify 共用同一口径；缺层抛 LookupError/ValueError
    由调用方映射为各自的业务错误。
    verticality_fingerprint（issue #268）：垂直度标定内容指纹，仅在已标定时并入——
    重测垂直度 → 指纹变化 → 下游 ΔT_mean 样本与补偿经验自动失效（防双重计数）。
    """
    from embodied_agent.calibration.homography_catalog import PURPOSE_TRAY_BLOCK_TOP, PURPOSE_TRAY_FLOOR

    fingerprints = {
        "source": catalog.inspect(source_waypoint).scope().resolve().fingerprint,
        "tray_floor": catalog.inspect(target_waypoint).scope(PURPOSE_TRAY_FLOOR).resolve().fingerprint,
        "tray_block_top": catalog.inspect(target_waypoint).scope(PURPOSE_TRAY_BLOCK_TOP).resolve().fingerprint,
    }
    if verticality_fingerprint is not None:
        fingerprints["verticality"] = verticality_fingerprint
    return fingerprints


__all__ = [
    "DEFAULT_CALIBRATION_ROOT",
    "IDENTITY_QUATERNION",
    "PlacementCorrectionStore",
    "PlacementSample",
    "RigidCorrection",
    "apply_correction",
    "mean_correction",
    "normalize_quaternion",
    "quaternion_angle_deg",
    "quaternion_inverse",
    "relative_correction",
    "resolve_layer_fingerprints",
    "rotate_vector",
]
