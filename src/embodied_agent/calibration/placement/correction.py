# SPDX-License-Identifier: Apache-2.0
"""放置域残留公共件：相对校正数学、标定指纹解析、放置高度偏移持久化。

手动六自由度校正（ΔT_mean）机制已整套退役（issue #594，ADR 0013 收官）：
校正会话/样本/迁移全部删除。本模块保留三类仍被生产消费的能力：

- `relative_correction`：ΔT = inverse(T_raw)·T_actual 相对位姿求解，
  垂直度点动 ΔR 求解（calibration/verticality/math.py）仍消费；
- `resolve_calibration_fingerprints`：基础标定指纹统一解析入口，
  补偿会话与失效链测试仍消费；
- `PlaceHeightOffsetStore`：放置高度偏移（ADR 0013 保留的独立 Z 通道）的
  存取。唯一写方曾是一次性折算迁移（已随退役删除），现为只读存量通道——
  已迁移机器保留现值，新机器恒 0。

刚体校正施加数学（`RigidCorrection`/`apply_correction`）唯一实现地在
`robot_protocol.compensation_math`（issue #679 下沉），本模块不转发。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from embodied_agent.atomic_io import write_json_verified
from embodied_agent.camera.store import effective_camera_model
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.compensation_math import RigidCorrection
from robot_protocol.pose import RobotPose, quaternion_inverse, quaternion_multiply, rotate_vector

SCHEMA_VERSION = 1
DEFAULT_CALIBRATION_ROOT = Path("runtime_config/calibration")


def relative_correction(raw: RobotPose, actual: RobotPose) -> RigidCorrection:
    """计算 ``ΔT = inverse(T_raw) * T_actual``。"""
    inverse = quaternion_inverse(raw.quaternion)
    delta_base = (actual.x - raw.x, actual.y - raw.y, actual.z - raw.z)
    translation = rotate_vector(inverse, delta_base)
    quaternion = quaternion_multiply(inverse, actual.quaternion)
    return RigidCorrection(translation, quaternion)


class PlaceHeightOffsetStore:
    """放置高度偏移（米，世界系，正 = 抬高）的原子持久化（ADR 0013 独立 Z 通道）。

    磁盘路径保持 ``runtime_config/calibration/placement_correction/place_height.json``
    不变——存量机器已迁移的值继续生效。
    """

    def __init__(self, calibration_root: Path | str = DEFAULT_CALIBRATION_ROOT) -> None:
        self.root = Path(calibration_root) / "placement_correction"
        self.place_height_path = self.root / "place_height.json"

    def save_place_height_offset(self, offset_m: float) -> None:
        """落盘放置高度偏移（写后校验）。"""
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


def resolve_calibration_fingerprints(
    camera_model_store,
    *,
    verticality_fingerprint: str | None = None,
    cup_eccentricity_fingerprint: str | None = None,
    distortion_apply: bool = True,
) -> dict[str, str]:
    """当前基础标定指纹统一解析入口（#590：全局相机模型单指纹）。

    自动补偿与 place-verify 共用同一口径；模型未标定抛 LookupError 由调用方
    映射为各自的业务错误。字段名 layer_fingerprints 为历史沿用——内容现为
    {camera_model, verticality?, cup_eccentricity?}，旧三层指纹经验自动失效
    （诚实清零）。
    verticality_fingerprint（issue #268）：垂直度标定内容指纹，仅在已标定时并入——
    重测垂直度 → 指纹变化 → 下游补偿经验自动失效（防双重计数）。
    cup_eccentricity_fingerprint（issue #735）：杯尖偏心 w 的内容指纹（独立工具
    标定 store 即时计算），仅在已测量时并入——w 重测/置零/删除 → 指纹变化 →
    经验自动失效（ADR 0023「重测变化即失效链触发」语义从相机模型指纹里拆出、
    粒度细化到 w 自身；相机模型重标不再连带作废 w）。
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
# runtime_config 只认契约。退役后目录唯一内容是 place_height.json（样本/证据/
# 会话标记随机制删除，遗留文件不读取、可人工清理）。


def _create_placement_correction_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _validate_placement_correction(path: Path) -> None:
    """放置高度偏移数据完整性：place_height.json 存在时必须可解析且偏移为有限数。"""
    store = PlaceHeightOffsetStore(path.parent)
    try:
        offset = store.load_place_height_offset()
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeConfigError(f"放置高度偏移数据格式无效: {store.root}") from exc
    if not math.isfinite(offset):
        raise RuntimeConfigError(f"放置高度偏移必须是有限数: {store.root}")


PLACEMENT_CORRECTION_CONFIG_ITEM = RuntimeConfigItem(
    key="calibration/placement_correction",
    kind="dir",
    create_default=_create_placement_correction_dir,
    validate=_validate_placement_correction,
)


__all__ = [
    "DEFAULT_CALIBRATION_ROOT",
    "PLACEMENT_CORRECTION_CONFIG_ITEM",
    "PlaceHeightOffsetStore",
    "relative_correction",
    "resolve_calibration_fingerprints",
]
