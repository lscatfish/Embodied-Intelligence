"""吸盘垂直度标定：带载倾斜的法兰系常量校正（issue #268 / #254）。

物理依据：杯子（含软壁带载变形）的倾斜方向在法兰系里固结。操作工吸住块提到安全
高度后，点动 roll/pitch 直到块底面与台面平行，记录法兰姿态 R_jog，则

    ΔR = R_nom(rz_确认)⁻¹ · R_jog        （完整旋转，不剥离扭转）

是法兰系常量校正。跨 rz 精确性：R_nom(rz)·R_nom(rz_ref)⁻¹ = Rz(rz−rz_ref)，而 Rz 保 ẑ，
故合成姿态 R_nom(rz)·ΔR 在任意 rz 下杯轴恒垂直（对完整 ΔR 精确成立；
剥离扭转只保法兰 ẑ 的映射、不保真实杯轴 d 的映射，反而引入误差）。
操作工的 yaw 点动不污染 ΔR：参考姿态以确认时刻的实测 rz 构建，yaw 点动被参考自然吸收。

流程位置：颜色标定之后、N 点标定之前（anchor 时杯轴已正，地图更干净）。
失效链：本标定的指纹并入三层单应指纹——重测后六自由度样本与补偿经验自动失效。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from embodied_agent.atomic_io import write_json, write_json_verified
from embodied_agent.calibration.placement import (
    DEFAULT_CALIBRATION_ROOT,
    RigidCorrection,
    relative_correction,
)
from embodied_agent.robot.pose import RobotPose

VERTICALITY_SCHEMA_VERSION = 1
TOOL_TIP_SCHEMA_VERSION = 1


def measure_tilt_correction(
    *,
    reference_quaternion: tuple[float, float, float, float],
    jogged_quaternion: tuple[float, float, float, float],
) -> RigidCorrection:
    """由点动确认的法兰姿态解算垂直度校正：ΔR = R_nom(rz_确认)⁻¹ · R_jog（完整旋转）。

    参考四元数必须以确认时刻的实测 rz 构建（R_nom = rpy(参考rx, 参考ry, rz_确认)），
    操作工的 yaw 点动由此被参考吸收、不进入 ΔR。
    """
    reference = RobotPose(
        qw=reference_quaternion[0], qx=reference_quaternion[1], qy=reference_quaternion[2], qz=reference_quaternion[3]
    )
    jogged = RobotPose(
        qw=jogged_quaternion[0], qx=jogged_quaternion[1], qy=jogged_quaternion[2], qz=jogged_quaternion[3]
    )
    delta = relative_correction(reference, jogged)
    return RigidCorrection(quaternion=delta.quaternion)


class VerticalityStore:
    """垂直度校正的持久化：correction.json（校正+参考+时间戳）与会话恢复标记。"""

    def __init__(self, calibration_root: Path | str = DEFAULT_CALIBRATION_ROOT) -> None:
        self.root = Path(calibration_root) / "verticality"
        self.correction_path = self.root / "correction.json"
        self.tool_tip_path = self.root / "tool_tip.json"
        self.session_marker_path = self.root / "session.json"

    def load(self) -> RigidCorrection | None:
        """读取垂直度校正；未标定返回 None（合成层按单位校正处理）。"""
        if not self.correction_path.exists():
            return None
        data = json.loads(self.correction_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != VERTICALITY_SCHEMA_VERSION:
            raise ValueError("不支持的垂直度校正格式")
        values = [float(value) for value in data["quaternion"]]
        if len(values) != 4:
            raise ValueError("垂直度校正四元数必须为四个数")
        return RigidCorrection(quaternion=(values[0], values[1], values[2], values[3]))

    def save(self, correction: RigidCorrection, *, reference: dict[str, Any]) -> None:
        payload = {
            "schema_version": VERTICALITY_SCHEMA_VERSION,
            "quaternion": [float(value) for value in correction.quaternion],
            "reference": dict(reference),
            "measured_at": datetime.now().isoformat(),
        }
        write_json_verified(self.correction_path, payload, error_message="垂直度校正写后校验失败")

    def delete(self) -> None:
        self.correction_path.unlink(missing_ok=True)

    # ─── 工具尖点 t̄（issue #291 工具刚体标定；与 ΔR 独立生命周期——杯物理几何不随 ΔR 测量变） ───

    def save_tool_tip(self, tool_tip: tuple[float, float, float], *, presses: int, residual_rms_mm: float) -> None:
        """落盘法兰系杯尖向量 t̄（米）与解算质量；写后校验。"""
        payload = {
            "schema_version": TOOL_TIP_SCHEMA_VERSION,
            "tool_tip": [float(value) for value in tool_tip],
            "presses": int(presses),
            "residual_rms_mm": float(residual_rms_mm),
            "measured_at": datetime.now().isoformat(),
        }
        write_json_verified(self.tool_tip_path, payload, error_message="工具尖点写后校验失败")

    def load_tool_tip(self) -> tuple[float, float, float] | None:
        """读取法兰系杯尖向量；未标定返回 None（anchor 按旧口径不补偿）。"""
        if not self.tool_tip_path.exists():
            return None
        data = json.loads(self.tool_tip_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != TOOL_TIP_SCHEMA_VERSION:
            raise ValueError("不支持的工具尖点格式")
        values = [float(value) for value in data["tool_tip"]]
        if len(values) != 3 or not all(math.isfinite(value) for value in values):
            raise ValueError("工具尖点必须是三个有限数")
        return (values[0], values[1], values[2])

    def tool_tip_status(self) -> dict[str, Any] | None:
        """状态展示用：t̄（mm）、压点数、残差与测量时间；未标定返回 None。"""
        if not self.tool_tip_path.exists():
            return None
        data = json.loads(self.tool_tip_path.read_text(encoding="utf-8"))
        tip = data.get("tool_tip")
        return {
            "tool_tip_mm": [float(value) * 1000.0 for value in tip] if isinstance(tip, list) else None,
            "presses": data.get("presses"),
            "residual_rms_mm": data.get("residual_rms_mm"),
            "measured_at": data.get("measured_at"),
        }

    def delete_tool_tip(self) -> None:
        self.tool_tip_path.unlink(missing_ok=True)

    def reference(self) -> dict[str, Any] | None:
        """状态展示用：参考观察位与测量时间。"""
        if not self.correction_path.exists():
            return None
        data = json.loads(self.correction_path.read_text(encoding="utf-8"))
        return {"reference": data.get("reference"), "measured_at": data.get("measured_at")}

    def fingerprint(self) -> str | None:
        """内容指纹（失效链用）：未标定返回 None（指纹键缺省，旧样本不受影响）。

        覆盖 ΔR 与工具尖点 t̄（issue #291）：t̄ 参与 anchor 地图基准补偿，
        重测后旧标定层/六自由度样本/补偿经验一并按指纹失效。
        """
        if not self.correction_path.exists():
            return None
        data = json.loads(self.correction_path.read_text(encoding="utf-8"))
        tool_tip = None
        if self.tool_tip_path.exists():
            tool_tip = json.loads(self.tool_tip_path.read_text(encoding="utf-8")).get("tool_tip")
        content = json.dumps(
            {"quaternion": data.get("quaternion"), "reference": data.get("reference"), "tool_tip": tool_tip},
            sort_keys=True,
        )
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    # ─── 会话恢复标记 ───

    def save_session_marker(self, session: dict[str, Any]) -> None:
        write_json(self.session_marker_path, {"schema_version": VERTICALITY_SCHEMA_VERSION, "session": dict(session)})

    def load_session_marker(self) -> dict[str, Any] | None:
        if not self.session_marker_path.exists():
            return None
        data = json.loads(self.session_marker_path.read_text(encoding="utf-8"))
        if data.get("schema_version") != VERTICALITY_SCHEMA_VERSION or not isinstance(data.get("session"), dict):
            raise ValueError("不支持的垂直度会话标记格式")
        return dict(data["session"])

    def clear_session_marker(self) -> None:
        self.session_marker_path.unlink(missing_ok=True)


__all__ = [
    "VERTICALITY_SCHEMA_VERSION",
    "VerticalityStore",
    "measure_tilt_correction",
]
