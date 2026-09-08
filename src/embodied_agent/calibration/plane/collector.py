# SPDX-License-Identifier: Apache-2.0
"""平面标定阶段采样协作者（issue #842 自 ``plane/session`` 独立成件，照 homography ``SweepPointScanner`` 先例）。

``PlaneSampleCollector`` 是 slot/table 两步骤共用的子动作单点实现，``SLOT_COLORS``
（阶段 A 每帧检测全部六色槽印刷）随之迁入；会话错误类 ``PlaneCalibrationError``
在 ``plane/errors``。阶段身份是显式参数（``phase``）而非会话隐式状态。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.homography.capture_utils import capture_for_session, detect_frame
from embodied_agent.calibration.plane.errors import PlaneCalibrationError
from embodied_agent.vision.opencv.backend import ObservationPoseMismatchError, validate_observation_pose
from embodied_agent.vision.opencv.touch_estimate import estimate_touch_zs
from robot_protocol.colors import TRAY_COLORS_EN, to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.calibration.plane.session import PlaneCalibrationSession
    from embodied_agent.config import AppConfig
    from embodied_agent.vision.opencv.detection_service import DetectionService
    from robot_protocol.pose import RobotPose

# 阶段 A 每帧检测全部六色槽印刷（无排除；#1812：槽色严格六色，用 TRAY_COLORS_EN
# 而非随 ZH_TO_EN 扩成九色，防青/粉/棕污染槽集合）
SLOT_COLORS: tuple[str, ...] = tuple(TRAY_COLORS_EN)


class PlaneSampleCollector:
    """阶段采样协作者：slot/table 两步骤共用的子动作单点实现（照 SweepPointScanner 先例）。

    阶段身份是显式参数（``phase`` ∈ slot/table，由步骤自身传入）而非会话隐式
    状态——删除任一步骤不影响另一阶段的采样语义（规范 §2.2 硬条款 1）。
    """

    def __init__(
        self,
        *,
        robot,
        motion,
        waypoints,
        detection: DetectionService | None,
        config: AppConfig | None,
        get_context: Callable | None,
        log: Callable[[str, str], None],
    ):
        self._robot = robot
        self._motion = motion
        self._waypoints = waypoints
        self._detection = detection
        self._config = config
        self._get_context = get_context
        self._log = log

    async def touch(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """记录一次触摸（阶段 A 盘面任意空位 / 阶段 B 标定块顶面）：GETPOSE z 入账。

        高度只信触摸（issue #660/#661）：面积估高对掩码面积漂移灵敏，已退出指令 z 链路。
        校验当前 z 比本阶段观察位至少低 anchor_min_drop_m（防把观察位高度当触摸，
        issue #190 同口径）。
        """
        pose = await self._robot.get_pose()
        waypoint = session.table_waypoint if phase == "table" else session.slot_waypoint
        obs = self._waypoints.get(waypoint)
        min_drop = self._config.anchor_min_drop_m
        if obs is not None and obs.z - pose.z < min_drop:
            target = "盘面" if phase == "slot" else "标定块顶面"
            raise PlaneCalibrationError(
                f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                f"请先点动下降轻触{target}（z 至少比观察位低 {min_drop * 1000:.0f}mm），再记录触摸"
            )
        samples = session.slot_touch_samples if phase == "slot" else session.table_touch_samples
        samples.append(pose.z)
        self._log(
            "plane_calibration_touch",
            f"触摸入账（阶段 {phase}）: z={pose.z * 1000:.1f}mm（第 {len(samples)} 点）",
        )
        return {
            "ok": True,
            "phase": phase,
            "touch_z": pose.z,
            "slot_touch_count": len(session.slot_touch_samples),
            "table_touch_count": len(session.table_touch_samples),
        }

    async def capture(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """原地手动拍一帧并入账（当前臂位姿，朝向闸校验）——面积估高仅作交叉校验。"""
        return await self._capture_and_account(session, phase)

    async def grid_sweep(self, session: PlaneCalibrationSession, phase: str, index: int | None = None) -> dict:
        """自动网格扫一个点：移臂（以观察位为中心、朝向锁 reference_pose）→ 拍照 → 入账。

        index 为全局点序号；缺省按游标推进，扫完 shape 全部点后 grid_done=True
        （前端循环停止；更多帧可经 capture / jog + capture 补充）。
        """
        center = self._grid_center(session, phase)
        total = session.shape.total_points
        idx = index if index is not None else session.grid_index
        if index is None and session.grid_done:
            raise PlaneCalibrationError("本阶段网格已扫完，可用「拍照」或点动换位后补拍")
        if not 0 <= idx < total:
            raise PlaneCalibrationError(f"网格点序号越界: {idx}（共 {total} 点）")
        dx, dy = session.shape.offsets(session.grid_step_mm / 1000.0, session.grid_step_mm / 1000.0)[idx]
        ref = session.stored.model.reference_pose
        target = replace(center, x=center.x + dx, y=center.y + dy, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)
        await self._motion.move_sweep(target)
        session.grid_index = idx + 1
        session.grid_done = session.grid_index >= total
        result = await self._capture_and_account(session, phase)
        result["index"] = idx
        result["grid_index"] = session.grid_index
        result["grid_total"] = total
        result["grid_done"] = session.grid_done
        return result

    # ─── 内部 ───

    async def _estimate_color(
        self, session: PlaneCalibrationSession, image_path: str, color: str, pose, phase: str
    ) -> list[float]:
        """一帧单色检测 → 逐检测估平面接触 z（面积口径 #639，共享原语 estimate_touch_zs）。

        档案查询用会话实际观察位（阶段 A=模块 1 标定观察位、阶段 B=源区台面），
        非默认观察位标定不落到错误 waypoint。单个方形先验不符（误识别）只跳过
        该检测，不拖垮整帧。
        """
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise PlaneCalibrationError(f"无法读取图像: {image_path}")
        waypoint = session.table_waypoint if phase == "table" else session.slot_waypoint
        detections, _ = await detect_frame(
            self._detection, image, color, waypoint, vision_backend=self._config.vision_backend
        )
        block_edge = float(getattr(self._config, "block_edge_mm", 30.0))
        zs = await estimate_touch_zs(session.stored.model, detections, pose, block_edge)
        return [z for z in zs if z is not None]

    def _grid_center(self, session: PlaneCalibrationSession, phase: str) -> RobotPose:
        """网格中心：阶段 A = 模型标定基准（reference_pose，托盘观察位）；
        阶段 B = 源区观察位（朝向统一锁 reference_pose）。
        """
        ref = session.stored.model.reference_pose
        if phase == "slot":
            return replace(ref, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)
        source = self._waypoints.get(SOURCE_AREA_OBS)
        if source is None:
            raise PlaneCalibrationError("源区观察位未示教，请先在点位与校核页示教")
        return replace(source, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)

    async def _capture_and_account(self, session: PlaneCalibrationSession, phase: str) -> dict:
        """拍一帧并入账：朝向闸 → 拍照 → 逐色检测入账（阶段 A 全六色 / 阶段 B 只检标定色）。

        面积估高样本仅作交叉校验（issue #660 后不再是存档来源）；逐检测估高值逐帧落日志
        （观测缺口：漂移回溯需要帧级数值，不能只记计数）。
        """
        model = session.stored.model
        # 每次拍摄校验相机朝向（复用 backend 公开姿态守卫 validate_observation_pose，不重复实现）
        try:
            validate_observation_pose(model, await self._robot.get_pose())
        except ObservationPoseMismatchError as exc:
            raise PlaneCalibrationError(str(exc)) from exc
        image_path = await capture_for_session(self._get_context, PlaneCalibrationError)
        pose = await self._robot.get_pose()
        detail: dict[str, dict] = {}
        z_detail: dict[str, list[float]] = {}
        if phase == "slot":
            for color in SLOT_COLORS:
                estimates = await self._estimate_color(session, image_path, color, pose, phase)
                if len(estimates) >= 2:
                    # 同色多检：疑似托盘上残留物块 → 该色当帧不入账 + 警告（数据卫生，不阻断）
                    session.slot_skipped[color] = session.slot_skipped.get(color, 0) + 1
                    warning = (
                        f"一帧检出 {len(estimates)} 个{to_zh(color)}方块，疑似托盘上残留物块，本帧{to_zh(color)}不入账"
                    )
                    session.warnings.append(warning)
                    detail[color] = {"count": 0, "skipped_multi": len(estimates)}
                elif estimates:
                    session.slot_samples.setdefault(color, []).append(estimates[0])
                    session.slot_counts[color] = session.slot_counts.get(color, 0) + 1
                    detail[color] = {"count": 1, "skipped_multi": 0}
                    z_detail[to_zh(color)] = [round(estimates[0] * 1000.0, 1)]
                else:
                    detail[color] = {"count": 0, "skipped_multi": 0}
        else:
            estimates = await self._estimate_color(session, image_path, session.color, pose, phase)
            session.table_samples.extend(estimates)
            detail[session.color] = {"count": len(estimates)}
            if estimates:
                z_detail[to_zh(session.color)] = [round(z * 1000.0, 1) for z in estimates]
        session.last_capture = {"image_filename": Path(image_path).name, "detail": detail}
        self._log(
            "plane_calibration_capture",
            f"拍摄入账（阶段 {phase}，交叉校验）: "
            + (
                f"槽样本 {dict(session.slot_counts)}，帧估高 {z_detail}"
                if phase == "slot"
                else f"块顶样本 {len(session.table_samples)}，帧估高 {z_detail}"
            ),
        )
        return {
            "ok": True,
            "phase": phase,
            "last_capture": session.last_capture,
            "slot_counts": dict(session.slot_counts),
            "slot_skipped": dict(session.slot_skipped),
            "table_sample_count": len(session.table_samples),
            "warnings": list(session.warnings),
        }


__all__ = ["SLOT_COLORS", "PlaneSampleCollector"]
