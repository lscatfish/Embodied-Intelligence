# SPDX-License-Identifier: Apache-2.0
"""杯尖水平偏心双触测量纯数学 + 持久化（issue #658，ADR 0023；#735 从 homography 拆出）。

物理模型：杯尖接触点 P 固定，两次触摸各记法兰位姿 F_i（姿态相差约 90° 世界 yaw），
F_i + R_i·t̄ = P，两式相消得 (Rz(rz_a) − Rz(rz_b))·w = F_b − F_a（xy 二维线性系统）。
w = [R_rest·t̄]_xy 是「rz=0 名义姿态下的杯尖水平偏心」：生产姿态族
R_final(rz) = Rz(rz)·R_rest（rx/ry 锁观察位基准、ΔR 右乘恒定，RPY 先 yaw  convention）
下 [R_final(rz)·t̄]_xy = Rz(rz)·w 精确成立，故只需 xy 二维解——t̄ 轴向分量在纯 yaw
姿态差下不可观，抓取回退也不需要它。

测量纪律（现场物理约束）：两触摸姿态以观察位 rz 为中心 ±45°（相对彼此 90°）——
从观察位直接转 90° 会撞相机/机械臂。触摸姿态由服务命令到 ΔR 校正后的位姿
（与生产抓取同姿态族，解出的 w 才能直接进抓取回退），人工仅 z 向点动接触。

守卫（不满足即拒收，不猜）：yaw 间隔 90°±15°；两触姿态倾斜一致（rx/ry 各 ≤2°）；
两触 z 一致（≤2mm——同一点在纯 yaw 旋转下 [R·t̄]_z 不变，不一致说明没触同一点）；
|w| ≤ 20mm（超出说明两次触摸没触同一点或块被碰动）。

持久化（issue #735）：w 不再随相机模型发布（领域上属工具标定而非相机标定），
独立落 ``runtime_config/calibration/tool/cup_eccentricity.json``；内容指纹即时计算
（verticality ``fingerprint()`` 先例，不落盘指纹字段）——重测变化经失效链第三键
``cup_eccentricity`` 触发下游放置校正样本与补偿经验作废（语义同 ADR 0023 的
「重测变化即失效链触发」，粒度从相机模型整枚指纹细化为 w 自身）。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from embodied_agent.atomic_io import write_json_verified
from embodied_agent.calibration.placement.correction import DEFAULT_CALIBRATION_ROOT
from robot_protocol.pose import RobotPose

# 双触守卫阈值
YAW_SEPARATION_DEG = 90.0
YAW_SEPARATION_TOLERANCE_DEG = 15.0
TILT_CONSISTENCY_TOLERANCE_DEG = 2.0
Z_CONSISTENCY_TOLERANCE_M = 0.002
MAX_ECCENTRICITY_M = 0.020

TOOL_SCHEMA_VERSION = 1


class CupEccentricityError(ValueError):
    """双触测量守卫拒收（yaw 间隔/姿态一致性/z 一致性/偏心幅值越界）。"""


def solve_cup_eccentricity(touch_a: RobotPose, touch_b: RobotPose) -> tuple[float, float]:
    """两次触摸位姿 → 杯尖水平偏心 w = (wx, wy)（米）。

    (Rz(rz_a) − Rz(rz_b))·w = (F_b − F_a)_xy：2×2 系统 det = 2−2cos(Δyaw)，
    Δyaw=90° 时 det=2，条件数最好。守卫拒收抛 CupEccentricityError。
    """
    delta_yaw_deg = math.degrees(touch_a.rz - touch_b.rz)
    # 折到 [-180, 180) 再取偏离 90° 的程度（±90° 等价——方程对换侧不变号）
    wrapped = (delta_yaw_deg + 180.0) % 360.0 - 180.0
    if abs(abs(wrapped) - YAW_SEPARATION_DEG) > YAW_SEPARATION_TOLERANCE_DEG:
        raise CupEccentricityError(
            f"两次触摸姿态 yaw 间隔 {abs(wrapped):.1f}°，偏离 90° 超过 {YAW_SEPARATION_TOLERANCE_DEG:.0f}°——"
            "请按流程在观察位 rz ±45° 两处分别触摸"
        )
    dtilt_x = abs(math.degrees(touch_a.rx - touch_b.rx))
    dtilt_y = abs(math.degrees(touch_a.ry - touch_b.ry))
    if dtilt_x > TILT_CONSISTENCY_TOLERANCE_DEG or dtilt_y > TILT_CONSISTENCY_TOLERANCE_DEG:
        raise CupEccentricityError(
            f"两次触摸姿态倾斜不一致（Δrx {dtilt_x:.1f}°/Δry {dtilt_y:.1f}°，"
            f"限 {TILT_CONSISTENCY_TOLERANCE_DEG:.0f}°）——请只用 z 向点动下降接触，不要动姿态"
        )
    if abs(touch_a.z - touch_b.z) > Z_CONSISTENCY_TOLERANCE_M:
        raise CupEccentricityError(
            f"两次触摸 z 不一致（差 {abs(touch_a.z - touch_b.z) * 1000.0:.1f}mm，"
            f"限 {Z_CONSISTENCY_TOLERANCE_M * 1000.0:.0f}mm）——疑似未触同一点或块被碰动，请检查标定块后重触"
        )
    dc = math.cos(touch_a.rz) - math.cos(touch_b.rz)
    ds = math.sin(touch_a.rz) - math.sin(touch_b.rz)
    det = dc * dc + ds * ds  # = 2−2cos(Δyaw)，yaw 间隔守卫已保证远离 0
    bx = touch_b.x - touch_a.x
    by = touch_b.y - touch_a.y
    # A = [[dc, -ds], [ds, dc]]，A⁻¹ = [[dc, ds], [-ds, dc]] / det
    wx = (dc * bx + ds * by) / det
    wy = (-ds * bx + dc * by) / det
    magnitude = math.hypot(wx, wy)
    if magnitude > MAX_ECCENTRICITY_M:
        raise CupEccentricityError(
            f"解算杯尖偏心 {magnitude * 1000.0:.1f}mm 超物理上限 {MAX_ECCENTRICITY_M * 1000.0:.0f}mm——"
            "疑似两次未触同一点，请检查标定块是否被碰动后重触"
        )
    return (wx, wy)


class ToolCalibrationStore:
    """杯尖偏心的持久化：cup_eccentricity.json（w + 测量时间）。

    w 值为 None 也是一次有效测量结果（「置零缺省」的显式发布，issue #735 定案 Q4）——
    文件存在即覆盖旧值；文件不存在 = 从未测量（指纹键缺省，旧样本不受影响）。
    """

    def __init__(self, calibration_root: Path | str = DEFAULT_CALIBRATION_ROOT) -> None:
        self.root = Path(calibration_root) / "tool"
        self.eccentricity_path = self.root / "cup_eccentricity.json"

    def load(self) -> tuple[float, float] | None:
        """读取杯尖偏心 w（米）；未测量/已置零/文件缺失返回 None（抓取回退置零）。"""
        record = self.load_record()
        if record is None:
            return None
        value = record["cup_eccentricity_xy"]
        if value is None:
            return None
        return (float(value[0]), float(value[1]))

    def load_record(self) -> dict[str, Any] | None:
        """状态展示用：{\"cup_eccentricity_xy\": [x,y]|None, \"measured_at\": ...}；未测量返回 None。"""
        if not self.eccentricity_path.exists():
            return None
        data = json.loads(self.eccentricity_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != TOOL_SCHEMA_VERSION:
            raise ValueError("不支持的杯尖偏心记录格式")
        return {"cup_eccentricity_xy": data.get("cup_eccentricity_xy"), "measured_at": data.get("measured_at")}

    def save(self, w: tuple[float, float] | None) -> None:
        """发布测量结果（None = 置零缺省的显式发布，触发指纹变化）。"""
        payload = {
            "schema_version": TOOL_SCHEMA_VERSION,
            "cup_eccentricity_xy": None if w is None else [float(w[0]), float(w[1])],
            "measured_at": datetime.now().isoformat(),
        }
        write_json_verified(self.eccentricity_path, payload, error_message="杯尖偏心写后校验失败")

    def delete(self) -> None:
        self.eccentricity_path.unlink(missing_ok=True)

    def fingerprint(self) -> str | None:
        """内容指纹（失效链第三键 ``cup_eccentricity`` 用）：未测量返回 None（指纹键缺省）。

        仅覆盖 w 值本身（verticality ``fingerprint()`` 先例：即时计算，不落盘指纹字段）——
        重测/置零/删除变化即指纹变化，下游放置校正样本与补偿经验经指纹机制自动作废。
        """
        if not self.eccentricity_path.exists():
            return None
        data = json.loads(self.eccentricity_path.read_text(encoding="utf-8"))
        content = json.dumps({"cup_eccentricity_xy": data.get("cup_eccentricity_xy")}, sort_keys=True)
        return hashlib.sha256(content.encode("utf-8")).hexdigest()


__all__ = [
    "MAX_ECCENTRICITY_M",
    "TILT_CONSISTENCY_TOLERANCE_DEG",
    "TOOL_SCHEMA_VERSION",
    "ToolCalibrationStore",
    "CupEccentricityError",
    "YAW_SEPARATION_DEG",
    "YAW_SEPARATION_TOLERANCE_DEG",
    "Z_CONSISTENCY_TOLERANCE_M",
    "solve_cup_eccentricity",
]
