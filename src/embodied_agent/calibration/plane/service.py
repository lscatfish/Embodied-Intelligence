# SPDX-License-Identifier: Apache-2.0
"""平面标定服务（issue #649 模块 2；#1878 测量输入制）。

块高 H（物理高度）与槽高 S（盘面相对台面，+高 −低）由人工测量输入；全链路唯一
保留的接触是模块 1 九点标定的锚定接触（**标定块摆在工作台台面上**，2026-09-25
现场裁决——托盘可能滑动，锚定不依赖托盘位置），anchor_touch_z 随相机模型落盘，
本服务只做换算与发布：

    台面 table_touch_z      = anchor_touch_z − H
    盘面 slot_floor_touch_z = table_touch_z + S

存档形状不变（仍是两个法兰系接触口径 z），下游 surface_geometry 自推导块高
= anchor − 台面 = 输入块高严格成立，消费方零改动（#1878 用户裁决：测量输入取代
盘面/块顶两次触摸，标定提速且少两次吸盘压缩误差进链）。发布走
store.update_plane_archives（热更新 + 指纹变化一次失效链，沿既有机制）。
"""

from __future__ import annotations

import asyncio
import math

from embodied_agent.calibration.plane.errors import PlaneCalibrationError
from embodied_agent.camera.store import CameraModelStore, PlaneArchives

# 盘面须明显高于台面（mm）：小于此值大概率是把台面当盘面量了（沿旧触摸链
# sanity「台面 ≥ 盘面 − 3mm」语义），只警告不阻断
MIN_TRAY_HEIGHT_MM = 3.0


class PlaneCalibrationService:
    """平面标定深模块（测量输入制，#1878）：无会话、无运动，publish 一步发布。"""

    def __init__(self, *, camera_model_store: CameraModelStore, logger=None):
        self._store = camera_model_store
        self._logger = logger

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    async def publish(self, *, block_height_mm: float, slot_height_mm: float) -> dict:
        """测量输入 → 平面存档发布：读模型 anchor_touch_z 换算两个接触 z 并写盘。

        前置：模块 1 相机模型已发布（store.load() 非 None 且带 anchor_touch_z）。
        返回发布结果（指纹 + 两个接触 z + 块高），warnings 携带输入合理性提示。
        """
        if not math.isfinite(block_height_mm) or block_height_mm <= 0:
            raise PlaneCalibrationError(f"块高必须为正数（收到 {block_height_mm}mm）", status_code=400)
        if not math.isfinite(slot_height_mm):
            raise PlaneCalibrationError(f"槽高必须是有限数（收到 {slot_height_mm}mm）", status_code=400)
        stored = await asyncio.to_thread(self._store.load)
        if stored is None:
            raise PlaneCalibrationError("请先完成相机模型标定（模块 1），再发布平面测量值")
        anchor_z = stored.model.anchor_touch_z
        h_m = block_height_mm / 1000.0
        table_touch = anchor_z - h_m
        slot_floor = table_touch + slot_height_mm / 1000.0
        warnings: list[str] = []
        if slot_height_mm < MIN_TRAY_HEIGHT_MM:
            warnings.append(
                f"槽高 {slot_height_mm:.1f}mm 低于 {MIN_TRAY_HEIGHT_MM:.0f}mm——盘面应明显高于台面，"
                "请确认量的是托盘盘面相对台面的高度"
            )
        archives = PlaneArchives(slot_floor_touch_z=slot_floor, table_touch_z=table_touch)
        try:
            updated = await asyncio.to_thread(self._store.update_plane_archives, archives)
        except ValueError as exc:
            raise PlaneCalibrationError(str(exc)) from exc
        self._log(
            "plane_calibration_publish",
            f"平面存档已发布（测量输入制，锚定台面口径）: 台面 {table_touch:.4f}m，盘面 {slot_floor:.4f}m"
            f"（anchor {anchor_z:.4f} − 块高 {block_height_mm:.1f}mm + 槽高 {slot_height_mm:+.1f}mm，"
            f"指纹 {updated.fingerprint[:8]}…）",
        )
        return {
            "ok": True,
            "published": True,
            "fingerprint": updated.fingerprint,
            "slot_floor_touch_z": slot_floor,
            "table_touch_z": table_touch,
            "block_height_m": h_m,
            "warnings": warnings,
        }


__all__ = [
    "MIN_TRAY_HEIGHT_MM",
    "PlaneCalibrationService",
]
