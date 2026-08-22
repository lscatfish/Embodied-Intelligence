"""归中定位（locate）模块（issue #734，ADR 0024）：粗定位 + 光心归中复检 + 步长自动反算。

多高度扫点标定序列中 tip 与 sweep 之间的自动步骤（序列即数据，步骤类薄封装在
``sweep.LocateCenterStep``，实质编排在本模块 ``Locator``——与 SweepPointScanner
同族的协作者形态）。三条职责：

1. **粗定位**（首标无相机模型）：观察位 + 沿 X/Y 各偏一个粗定位步长各拍一帧，
   三点（位姿， 色块像素）解出像素对法兰平移的雅可比 J（px/m）——取代
   #670 期 2 的 ``camera_to_suction_*`` 机械偏移盲猜（安装误差未知、无验证）。
   重标已有发布模型时跳过粗定位，直接用模型解算。
2. **归中 + 复检**：由 J（或模型）解算让色块落到光心的观察位姿（只改 x/y），
   就位后拍照复检——色块中心距光心（首标无模型用图像中心近似主点）超容差
   （图宽 × 2%）则按当前帧复用既有映射再修正（拍→算→移，不重采样），最多
   2 轮；仍不收敛显式报错中止，不静默放行。归中位记入 ``session.sweep_base_pose``。
3. **步长自动反算**（用户未手填步长时）：由像素-per-mm 比例 + 照片实际分辨率
   反算 X/Y 世界步长，使块的最外像素落点距光心 ≈ 图宽/图高的
   ``COVER_RADIUS_RATIO``——长方形画幅自然得到长方形网格（#670 期 2「不锁
   长宽比」的闭环）；写回 ``session.grid_step_mm/grid_step_y_mm`` 后扫点/可达性
   全链路沿用既有单值口径。反算精度不影响点对真值（点对 = 实测位姿 + 检测像素）。

失败语义（禁止过多兜底）：粗定位/复检任一帧检测不到色块 → 显式报错（提示确认
块在视野/到颜色页采样）；复检超轮不收敛 → 显式报错；可达性硬闸（#632）在
步长敲定后于本步执行，越界即报错引导缩小行列/挪块。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from embodied_agent.calibration.homography.capture_utils import capture_for_session, detect_frame
from embodied_agent.calibration.homography.reachability import (
    DEFAULT_GRID_STEP_MM,
    describe_gate_failure,
    find_unreachable,
    max_grid_step_mm,
)
from embodied_agent.camera.store import effective_camera_model
from embodied_agent.motion.optical_centering import centered_capture_pose
from robot_protocol.pose import RobotPose

# 复检容差：色块中心到光心的像素距离上限 = 图宽 × 本比例（归中目的是「块落画面
# 中部」供大覆盖扫点，非精密对准——3072 图宽下 ≈60px）
CENTER_TOLERANCE_RATIO = 0.02
# 复检最大修正轮数：每轮复用既有（粗/旧）映射按当前帧再修正，超上限显式报错
MAX_RECHECK_ROUNDS = 2
# 步长自动反算的覆盖目标：块的最外像素落点距光心 = 图宽/图高 × 本比例
# （留边距防块出画；#670 期 2 现场目标覆盖半径 ≥1200px，3072 图宽下 ≈1336px）
COVER_RADIUS_RATIO = 0.435

# 粗定位偏移帧的轴向偏移（米）：固定在观察位近旁的小偏移——J 是光心附近的局部
# 线性化，跟随网格步长（可能数百 mm）会把畸变/透视非线性掺进 J 使归中不收敛
ROUGH_OFFSET_M = DEFAULT_GRID_STEP_MM / 1000.0

# 粗定位子阶段（session.locate_stage 取值）：obs=观察位首帧 / offset_x / offset_y
# = 粗定位偏移帧 / recheck = 归中复检（模型路径从 obs 直达 recheck）
STAGE_OBS = "obs"
STAGE_OFFSET_X = "offset_x"
STAGE_OFFSET_Y = "offset_y"
STAGE_RECHECK = "recheck"


def solve_pixel_jacobian(samples: list[dict]) -> tuple[tuple[float, float], tuple[float, float]]:
    """三点粗定位样本 → 像素对法兰平移的雅可比 J（px/m，2×2）。

    samples = [{"pixel": (u, v), "pose": RobotPose}]，三点须为「观察位、+X 偏移、
    +Y 偏移」次序（不共线——偏移正交保证）。J[i][j] = 法兰沿 j 轴平移 1m 引起的
    像素第 i 分量变化；符号由实测数据自洽，无需任何相机/安装先验。
    """
    if len(samples) != 3:
        raise ValueError(f"粗定位需 3 点样本: {len(samples)}")
    s0, s1, s2 = samples
    dp1 = (s1["pixel"][0] - s0["pixel"][0], s1["pixel"][1] - s0["pixel"][1])
    dp2 = (s2["pixel"][0] - s0["pixel"][0], s2["pixel"][1] - s0["pixel"][1])
    d1 = (s1["pose"].x - s0["pose"].x, s1["pose"].y - s0["pose"].y)
    d2 = (s2["pose"].x - s0["pose"].x, s2["pose"].y - s0["pose"].y)
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-9:
        raise ValueError("粗定位三点共线，雅可比不可解")
    # J·[d1 d2] = [dp1 dp2]（列向量方程）→ J = [dp1 dp2]·[d1 d2]⁻¹
    offsets = np.array([[d1[0], d2[0]], [d1[1], d2[1]]], dtype=np.float64)
    pixels = np.array([[dp1[0], dp2[0]], [dp1[1], dp2[1]]], dtype=np.float64)
    jacobian = pixels @ np.linalg.inv(offsets)
    if abs(float(np.linalg.det(jacobian))) < 1e-6:
        raise ValueError("雅可比奇异：色块像素未随臂平移变化")
    return ((float(jacobian[0, 0]), float(jacobian[0, 1])), (float(jacobian[1, 0]), float(jacobian[1, 1])))


def jacobian_centered_pose(
    jacobian: tuple[tuple[float, float], tuple[float, float]],
    current_pose: RobotPose,
    current_pixel: tuple[float, float],
    target_pixel: tuple[float, float],
) -> RobotPose:
    """由 J 解算让色块从当前像素落到目标像素的观察位姿（只改 x/y，z 与姿态不变）。"""
    j = np.array(jacobian, dtype=np.float64)
    delta_p = np.array([target_pixel[0] - current_pixel[0], target_pixel[1] - current_pixel[1]], dtype=np.float64)
    delta_xy = np.linalg.inv(j) @ delta_p
    return replace(current_pose, x=current_pose.x + float(delta_xy[0]), y=current_pose.y + float(delta_xy[1]))


def auto_grid_steps_mm(
    px_per_m_x: float,
    px_per_m_y: float,
    *,
    image_size: tuple[int, int],
    max_index_x: float,
    max_index_y: float,
    cover_ratio: float = COVER_RADIUS_RATIO,
) -> tuple[float, float]:
    """步长自动反算（mm）：使块的最外像素落点距光心 ≈ 图宽/图高 × cover_ratio。

    max_index_x/y = 网格形状在单位步长下的最大索引偏移（shape.offsets(1, 1) 的
    最大 |dx|/|dy|；grid3x3 = 1、grid4x4 = 1.5）。长方形分辨率自然算出不等的
    X/Y 步长（可变长宽比铺满视野，issue #670 期 2 / #734）。
    """
    width, height = image_size
    step_px_x = cover_ratio * width / max_index_x
    step_px_y = cover_ratio * height / max_index_y
    return (step_px_x / px_per_m_x * 1000.0, step_px_y / px_per_m_y * 1000.0)


class Locator:
    """归中定位协作者：LocateCenterStep 的实质编排（逐 confirm 推进子阶段）。

    依赖经构造注入（与 SweepPointScanner 同族）；session_error 注入会话错误类
    （capture_for_session 同款形态，本模块不反向依赖 sweep）。
    """

    def __init__(
        self,
        *,
        robot,
        waypoints,
        motion,
        detection,
        config,
        store,
        get_context: Callable | None,
        log: Callable[[str, str], None],
        session_error: type,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._motion = motion
        self._detection = detection
        self._config = config
        self._store = store
        self._get_context = get_context
        self._log = log
        self._session_error = session_error

    async def advance(self, session) -> dict:
        """推进一个子阶段；归中复检通过（含步长敲定 + 可达性硬闸）时 done=True。"""
        if self._robot is None:
            raise self._session_error("机器人服务未注入", status_code=503)
        stage = session.locate_stage
        if stage == STAGE_OBS:
            return await self._advance_obs(session)
        if stage in (STAGE_OFFSET_X, STAGE_OFFSET_Y):
            return await self._advance_offset(session)
        return await self._advance_recheck(session)

    # ─── 子阶段 ───

    async def _advance_obs(self, session) -> dict:
        """抬臂回观察位；有模型直接一步归中进复检，无模型记录粗定位首帧。"""
        obs = self._waypoints.get(session.waypoint)
        await self._motion.return_to_base(obs)
        model = await self._load_model()
        if model is not None:
            det, _size, filename = await self._capture_detect(session)
            pose = await self._robot.get_pose()
            world_x_mm, world_y_mm = model.transform(
                det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=session.anchor["z"]
            )
            centered = centered_capture_pose(
                model,
                pose,
                (world_x_mm / 1000.0, world_y_mm / 1000.0),
                session.anchor["z"],
                camera_offset_xy_m=(self._config.camera_to_suction_dx, self._config.camera_to_suction_dy),
            )
            await self._motion.return_to_base(centered)
            session.locate_stage = STAGE_RECHECK
            self._log("camera_model_centered", "归中定位（模型光轴）：已就位于归中观察位，待复检")
            return {
                "ok": True,
                "done": False,
                "locate_stage": session.locate_stage,
                "image_filename": filename,
                "detection": det,
            }
        det, _size, filename = await self._capture_detect(session)
        pose = await self._robot.get_pose()
        session.locate_samples = [{"pixel": (det["center_u"], det["center_v"]), "pose": pose}]
        session.locate_stage = STAGE_OFFSET_X
        return {"ok": True, "done": False, "locate_stage": session.locate_stage, "image_filename": filename, "detection": det}

    async def _advance_offset(self, session) -> dict:
        """粗定位偏移帧：obs + 一个轴向偏移拍一帧；第二帧后解 J 并归中进复检。"""
        obs = self._waypoints.get(session.waypoint)
        offset = (ROUGH_OFFSET_M, 0.0) if session.locate_stage == STAGE_OFFSET_X else (0.0, ROUGH_OFFSET_M)
        await self._motion.move_sweep(replace(obs, x=obs.x + offset[0], y=obs.y + offset[1]))
        det, size, filename = await self._capture_detect(session)
        pose = await self._robot.get_pose()
        session.locate_samples.append({"pixel": (det["center_u"], det["center_v"]), "pose": pose})
        if session.locate_stage == STAGE_OFFSET_X:
            session.locate_stage = STAGE_OFFSET_Y
            return {"ok": True, "done": False, "locate_stage": session.locate_stage, "image_filename": filename, "detection": det}
        try:
            jacobian = solve_pixel_jacobian(session.locate_samples)
        except ValueError as exc:
            raise self._session_error(
                f"粗定位雅可比不可解（{exc}）——色块像素未随臂移动变化，"
                "疑似相机卡死/检测未刷新，请检查相机链路后重开会话（issue #734）"
            ) from exc
        session.locate_jacobian = jacobian
        # 无模型时主点未知，用图像中心近似（主点本就离图像中心不远，复检容差兜底）
        target = (size[0] / 2.0, size[1] / 2.0)
        centered = jacobian_centered_pose(jacobian, pose, session.locate_samples[-1]["pixel"], target)
        await self._motion.return_to_base(centered)
        session.locate_stage = STAGE_RECHECK
        self._log("camera_model_centered", "归中定位（粗定位雅可比）：3 点粗标定完成，已就位于归中观察位，待复检")
        return {"ok": True, "done": False, "locate_stage": session.locate_stage, "image_filename": filename, "detection": det}

    async def _advance_recheck(self, session) -> dict:
        """归中复检：色块中心距光心进容差 → 收尾（步长 + 可达性闸 + sweep_base）；
        超容差按当前帧复用既有映射再修正（最多 MAX_RECHECK_ROUNDS 轮）。"""
        det, size, filename = await self._capture_detect(session)
        model = await self._load_model()
        target = (model.principal_u, model.principal_v) if model is not None else (size[0] / 2.0, size[1] / 2.0)
        distance_px = math.hypot(det["center_u"] - target[0], det["center_v"] - target[1])
        tolerance_px = CENTER_TOLERANCE_RATIO * size[0]
        if distance_px <= tolerance_px:
            return await self._finalize(session, size, model, filename=filename, detection=det)
        if session.locate_rounds >= MAX_RECHECK_ROUNDS:
            raise self._session_error(
                f"归中复检 {session.locate_rounds} 轮仍未收敛：色块中心距光心 {distance_px:.0f}px"
                f"（容差 {tolerance_px:.0f}px）——请确认标定块未被遮挡/颜色档案有效后重开会话（issue #734）"
            )
        session.locate_rounds += 1
        pose = await self._robot.get_pose()
        if model is not None:
            world_x_mm, world_y_mm = model.transform(
                det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=session.anchor["z"]
            )
            corrected = centered_capture_pose(
                model,
                pose,
                (world_x_mm / 1000.0, world_y_mm / 1000.0),
                session.anchor["z"],
                camera_offset_xy_m=(self._config.camera_to_suction_dx, self._config.camera_to_suction_dy),
            )
        else:
            corrected = jacobian_centered_pose(
                session.locate_jacobian, pose, (det["center_u"], det["center_v"]), target
            )
        await self._motion.return_to_base(corrected)
        self._log(
            "camera_model_recenter",
            f"归中复检第 {session.locate_rounds} 轮修正：偏差 {distance_px:.0f}px 超容差 {tolerance_px:.0f}px，已按当前帧再移位",
        )
        return {"ok": True, "done": False, "locate_stage": session.locate_stage, "image_filename": filename, "detection": det}

    # ─── 收尾 ───

    async def _finalize(self, session, image_size: tuple[int, int], model, *, filename: str, detection: dict) -> dict:
        """复检通过：记 sweep_base = 当前位姿；步长为自动时反算写回；可达性硬闸。"""
        session.sweep_base_pose = await self._robot.get_pose()
        if session.grid_step_mm is None:
            step_x_mm, step_y_mm = self._auto_steps(session, image_size, model)
            session.grid_step_mm = step_x_mm
            session.grid_step_y_mm = step_y_mm
            self._log(
                "camera_model_auto_step",
                f"步长自动反算（铺满视野 {COVER_RADIUS_RATIO:.2%} 图宽/高）：X {step_x_mm:.0f}mm / Y {step_y_mm:.0f}mm",
            )
        violations = find_unreachable(
            session.sweep_base_pose,
            session.anchor["z"],
            grid_step_mm=session.grid_step_mm,
            grid_step_y_mm=session.grid_step_y_mm,
            raises_m=session.raises_m,
            shape=session.shape,
            scale=float(getattr(self._config, "camera_tier_step_scale", 0.0)) if self._config else 0.0,
        )
        if violations:
            max_step = max_grid_step_mm(
                session.sweep_base_pose,
                session.anchor["z"],
                grid_step_mm=session.grid_step_mm,
                raises_m=session.raises_m,
                shape=session.shape,
                grid_step_y_mm=session.grid_step_y_mm,
                scale=float(getattr(self._config, "camera_tier_step_scale", 0.0)) if self._config else 0.0,
            )
            message = describe_gate_failure(
                violations,
                waypoint=session.waypoint,
                grid_step_mm=session.grid_step_mm,
                grid_step_y_mm=session.grid_step_y_mm,
                max_step_mm=max_step,
            )
            self._log("camera_model_anchor_rejected", message)
            raise self._session_error(message)
        self._log(
            "camera_model_locate",
            f"归中复检通过：扫点基准=({session.sweep_base_pose.x * 1000:.1f},"
            f"{session.sweep_base_pose.y * 1000:.1f})mm（修正 {session.locate_rounds} 轮）",
        )
        return {
            "ok": True,
            "done": True,
            "locate_stage": STAGE_RECHECK,
            "locate_rounds": session.locate_rounds,
            "image_filename": filename,
            "detection": detection,
        }

    def _auto_steps(self, session, image_size: tuple[int, int], model) -> tuple[float, float]:
        """像素-per-mm 比例（J 列范数 / 模型两点差）→ 自动步长（mm）。"""
        unit_offsets = session.shape.offsets(1.0, 1.0)
        max_index_x = max(abs(dx) for dx, _ in unit_offsets)
        max_index_y = max(abs(dy) for _, dy in unit_offsets)
        if session.locate_jacobian is not None:
            jacobian = session.locate_jacobian
            px_per_m_x = math.hypot(jacobian[0][0], jacobian[1][0])
            px_per_m_y = math.hypot(jacobian[0][1], jacobian[1][1])
        else:
            px_per_m_x, px_per_m_y = self._model_px_per_m(session, image_size, model)
        return auto_grid_steps_mm(
            px_per_m_x,
            px_per_m_y,
            image_size=image_size,
            max_index_x=max_index_x,
            max_index_y=max_index_y,
        )

    @staticmethod
    def _model_px_per_m(session, image_size: tuple[int, int], model) -> tuple[float, float]:
        """有模型时的像素-per-mm：图像中心 ±100px 两点 transform 的世界差换算。"""
        width, height = image_size
        center = (width / 2.0, height / 2.0)

        def world_of(pixel: tuple[float, float]) -> tuple[float, float]:
            return model.transform(
                pixel[0], pixel[1], capture_pose=session.sweep_base_pose, plane_touch_z=session.anchor["z"]
            )

        wx0, wy0 = world_of(center)
        wx1, _ = world_of((center[0] + 100.0, center[1]))
        _, wy1 = world_of((center[0], center[1] + 100.0))
        return (100.0 / (abs(wx1 - wx0) / 1000.0), 100.0 / (abs(wy1 - wy0) / 1000.0))

    # ─── 内部 ───

    async def _load_model(self):
        """生效模型（畸变开关等效视图，issue #670 期 1）；未发布返回 None。"""
        stored = await asyncio.to_thread(self._store.load)
        effective = effective_camera_model(
            stored, distortion_apply=bool(getattr(self._config, "camera_distortion_apply", True))
        )
        return effective.model if effective is not None else None

    async def _capture_detect(self, session) -> tuple[dict, tuple[int, int], str]:
        """拍一帧并检测标定色块 → (检测 dict, (图宽, 图高), 图像文件名)；零检测显式报错。"""
        image_path = await capture_for_session(self._get_context, self._session_error)
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise self._session_error(f"无法读取图像: {image_path}")
        detections, profile_status = await detect_frame(
            self._detection, image, session.color, session.waypoint, vision_backend=self._config.vision_backend
        )
        if not detections:
            hint = (
                "档案可能已因光照变化失效，请到颜色标定页重采样"
                if profile_status == "calibrated"
                else "无颜色档案，使用默认阈值——请确认色块在视野内，到颜色标定页采样可提升检出率"
            )
            raise self._session_error(f"归中定位未检测到{session.color}色块：{hint}（issue #734）")
        height, width = image.shape[:2]
        detection = {**detections[0], "color": session.color}  # 附颜色供前端识别框渲染
        return detection, (int(width), int(height)), Path(image_path).name


__all__ = [
    "CENTER_TOLERANCE_RATIO",
    "COVER_RADIUS_RATIO",
    "MAX_RECHECK_ROUNDS",
    "Locator",
    "auto_grid_steps_mm",
    "jacobian_centered_pose",
    "solve_pixel_jacobian",
]
