# SPDX-License-Identifier: Apache-2.0
"""归中定位（locate）模块（issue #734，ADR 0024）：粗定位 + 光心归中复检 + 步长自动反算。

多高度扫点标定序列中 tip 与 sweep 之间的自动步骤（序列即数据，步骤类薄封装在
``sweep.LocateCenterStep``，实质编排在本模块 ``Locator``——与 SweepPointScanner
同族的协作者形态）。三条职责：

1. **粗定位**（首标无相机模型）：anchor 贴块位直上观测高度（XY 不动，现场
   裁决 2026-09-25——不回示教观察位）拍首帧，沿 X/Y 各偏一个粗定位步长
   （相对首帧）各拍一帧，三点（位姿， 色块像素）解出像素对法兰平移的雅可比
   J（px/m）——取代 #670 期 2 的 ``camera_to_suction_*`` 机械偏移盲猜（安装
   误差未知、无验证）。重标已有发布模型时跳过粗定位，直接用模型解算。
2. **锚定对心**（重标有发布模型，issue #1942）：模型解算标定块心世界坐标，
   法兰平移到块心正上方 → 接触段直线贴块 → 会话锚更新为重贴实测位 → 直线
   脱开——手贴偏差不再烘进新模型世界系（e 消于源头，推压学习生效前提）。
   首标无模型路径不受影响（e 仍由斜角自检修，#1863）。
3. **归中 + 复检**：由 J（或模型）解算让色块落到光心的观察位姿（只改 x/y），
   就位后拍照复检——色块中心距光心（首标无模型用图像中心近似主点）超容差
   （图宽 × 2%）则按当前帧复用既有映射再修正（拍→算→移，不重采样），最多
   2 轮；仍不收敛显式报错中止，不静默放行。归中位记入 ``session.sweep_base_pose``。
4. **步长自动反算**（用户未手填步长时）：由完整 2×2 方向映射（粗定位雅可比 /
   模型局部雅可比求逆，issue #771——两路径共用同一份全方向解算）+ 照片实际
   分辨率反算 X/Y 世界步长。覆盖半径逐轴取「铺满不出画」动态上界：
   min(理想覆盖 ``COVER_RADIUS_RATIO`` × 图宽/高, 半图宽/高 − 块像素半宽 −
   ``FRAME_MARGIN_RATIO`` 余量)——相机安装转角任意（不假设轴对齐）、块像素
   尺寸随拍照高度实测收紧；写回 ``session.grid_step_mm/grid_step_y_mm`` 后
   扫点/可达性全链路沿用既有单值口径。反算精度不影响点对真值（点对 = 实测
   位姿 + 检测像素）。

失败语义（禁止过多兜底）：粗定位/复检任一帧检测不到色块 → 显式报错（提示确认
块在视野/到颜色页采样）；复检超轮不收敛 → 显式报错；可达性硬闸（#632）在
步长敲定后于本步执行，越界即报错引导缩小行列/挪块。首帧未检出的恢复通道是
接管续跑（#1872）：人工挪相机找到块后 confirm 带 ``resume_at_current`` 从
当前位姿重启粗定位，不回示教观察位。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from embodied_agent.calibration.homography.capture_utils import (
    capture_for_session,
    detect_frame,
    select_calibration_detection,
)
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
# 步长自动反算的理想覆盖目标：块的最外像素落点距光心 = 图宽/图高 × 本比例
# （#670 期 2 现场目标覆盖半径 ≥1200px，3072 图宽下 ≈1336px）；issue #771 起
# 它是「铺满」动态上界的上限——实际覆盖半径还要受块感知余量约束收紧
COVER_RADIUS_RATIO = 0.435
# 块感知余量（「铺满」术语，issue #771）：最外落点的整块色块距画面边缘至少留
# 图宽 × 本比例——块像素尺寸随拍照高度变，余量保证任意高度下整块不出画
FRAME_MARGIN_RATIO = 0.02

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


def block_half_extents_px(detection: dict) -> tuple[float, float]:
    """色块检测四角 → u/v 两轴像素半宽（块感知余量的块尺寸来源；locate 步长反算与
    sweep 档首实测共用，issue #771/#773）。"""
    corners = detection["corners_px"]
    us = [point[0] for point in corners]
    vs = [point[1] for point in corners]
    return ((max(us) - min(us)) / 2.0, (max(vs) - min(vs)) / 2.0)


def auto_grid_steps_mm(
    jacobian: tuple[tuple[float, float], tuple[float, float]],
    *,
    image_size: tuple[int, int],
    max_index_x: float,
    max_index_y: float,
    block_extent_px: tuple[float, float] = (0.0, 0.0),
    cover_ratio: float = COVER_RADIUS_RATIO,
    margin_ratio: float = FRAME_MARGIN_RATIO,
) -> tuple[float, float]:
    """步长自动反算（mm）：issue #771 全方向解算 + 块感知动态覆盖。

    jacobian = 像素对法兰平移的完整 2×2 雅可比（px/m，J[i][j] = 法兰沿 j 轴平移
    1m 引起的像素第 i 分量变化）。方向信息必须保留：相机安装转角任意（0°/90°/
    180°/斜装），不得假设「法兰 X ↔ 图像宽、法兰 Y ↔ 图像高」轴对齐——旧列范数
    口径在 90° 安装下把 X 步按图宽配目标、实际落在图高轴，周围点全部出画。

    覆盖半径逐轴取「铺满不出画」动态上界：min(理想覆盖 cover_ratio × 图宽/高,
    半图宽/高 − 块像素半宽/半高 − 余量)，余量 = 图宽 × margin_ratio；块过大
    （拍照过近）致无可放半径 → ValueError，不静默放行。解算：四角点最坏位移
    （两轴贡献同轴绝对值叠加，±列/±行四组合取尽符号）受两轴半径约束，优先取
    两约束同时贴满的精确解（像素覆盖面积最大、角点恰压余量边界）；约束近平行
    或精确解出负步长的退化情形，退为各轴理想步长等比收缩到四角不出框。
    长方形画幅自然得到长方形网格（#670 期 2「不锁长宽比」）。
    """
    width, height = image_size
    radius_u = min(cover_ratio * width, width / 2.0 - block_extent_px[0] - margin_ratio * width)
    radius_v = min(cover_ratio * height, height / 2.0 - block_extent_px[1] - margin_ratio * width)
    if radius_u <= 0.0 or radius_v <= 0.0:
        raise ValueError(
            f"标定块像素过大（半宽 {block_extent_px[0]:.0f}/{block_extent_px[1]:.0f}px），"
            "余量后无可放半径——请抬高观察位拍照高度后重开会话"
        )
    jx = (jacobian[0][0], jacobian[1][0])  # 法兰 X 轴平移的像素位移向量（px/m）
    jy = (jacobian[0][1], jacobian[1][1])  # 法兰 Y 轴平移的像素位移向量（px/m）
    mag_x, mag_y = math.hypot(*jx), math.hypot(*jy)
    if mag_x < 1e-3 or mag_y < 1e-3:
        raise ValueError(f"雅可比列范数异常（X {mag_x:.1f} / Y {mag_y:.1f} px/m）")
    # 四角点最坏位移约束（sx/sy 单位 m）：a·sx + b·sy ≤ radius_u，c·sx + d·sy ≤ radius_v
    a = max_index_x * abs(jx[0])
    b = max_index_y * abs(jy[0])
    c = max_index_x * abs(jx[1])
    d = max_index_y * abs(jy[1])
    det = a * d - b * c
    if abs(det) > 1e-9 * (a * d + b * c):
        step_x = (radius_u * d - b * radius_v) / det
        step_y = (a * radius_v - radius_u * c) / det
        if step_x > 0.0 and step_y > 0.0:
            return (step_x * 1000.0, step_y * 1000.0)

    # 退化路径：各轴沿自身像素位移方向取「伸到覆盖框边」的理想步长，再按四角点
    # 最坏位移等比收缩（收缩时恰有一轴贴满）
    def _axis_ideal_step(axis: tuple[float, float], mag: float, max_index: float) -> float:
        unit_u, unit_v = axis[0] / mag, axis[1] / mag
        extent = min(
            radius_u / abs(unit_u) if abs(unit_u) > 1e-9 else math.inf,
            radius_v / abs(unit_v) if abs(unit_v) > 1e-9 else math.inf,
        )
        return extent / (max_index * mag)

    step_x = _axis_ideal_step(jx, mag_x, max_index_x)
    step_y = _axis_ideal_step(jy, mag_y, max_index_y)
    worst_u = a * step_x + b * step_y
    worst_v = c * step_x + d * step_y
    shrink = min(
        1.0,
        radius_u / worst_u if worst_u > 0.0 else 1.0,
        radius_v / worst_v if worst_v > 0.0 else 1.0,
    )
    return (step_x * shrink * 1000.0, step_y * shrink * 1000.0)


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

    async def advance(self, session, *, resume_at_current: bool = False) -> dict:
        """推进一个子阶段；归中复检通过（含步长敲定 + 可达性硬闸）时 done=True。

        resume_at_current（接管续跑，#1872）：示教观察位首帧照不到（视野小/块偏出）
        时人工找块后，从**当前位姿**重启粗定位——不回示教观察位；此前已采的粗定位
        样本位姿-像素对应被点动破坏，一并作废（阶段回 obs、清样本/雅可比/轮数）。
        """
        if self._robot is None:
            raise self._session_error("机器人服务未注入", status_code=503)
        if resume_at_current:
            session.locate_stage = STAGE_OBS
            session.locate_samples = []
            session.locate_jacobian = None
            session.locate_rounds = 0
            session.locate_anchor_pose = await self._robot.get_pose()
            self._log(
                "camera_model_locate_resume",
                "归中定位接管续跑：以当前位姿重启粗定位（人工找块后，不回示教观察位）",
            )
        stage = session.locate_stage
        if stage == STAGE_OBS:
            return await self._advance_obs(session, resume=resume_at_current)
        if stage in (STAGE_OFFSET_X, STAGE_OFFSET_Y):
            return await self._advance_offset(session)
        return await self._advance_recheck(session)

    # ─── 子阶段 ───

    async def _lift_to_obs_height(self, session) -> None:
        """anchor 贴块位直上观测高度（现场裁决 2026-09-25）：XY 保持锚定处
        （臂就贴在块正上方，块大概率已在视野内）、Z 取示教观察位高度、姿态取
        观察位姿态（RZ 锁定，ADR 0014——法兰转 RZ 模型解算失效，贴块时示教器
        动过姿态也要换回）——不回示教观察位，就地开始定位/扫点。
        执行原语 = 直线插值（lift_off_line/movel）：吸盘脱开块顶前 XY 不得
        漂移，movej 关节曲线屈臂起步会把块横拖离锚定点（#125 同源）。"""
        obs = self._waypoints.get(session.waypoint)
        current = await self._robot.get_pose()
        lifted = replace(current, z=obs.z, qw=obs.qw, qx=obs.qx, qy=obs.qy, qz=obs.qz)
        await self._motion.lift_off_line(lifted)

    async def _advance_obs(self, session, *, resume: bool = False) -> dict:
        """贴块直上观测高度（接管续跑跳过——就用当前位姿）；有模型先锚定对心
        （#1942 重贴并更新会话锚）再归中进复检，无模型记录粗定位首帧。"""
        if not resume:
            await self._lift_to_obs_height(session)
        model = await self._load_model()
        if model is not None:
            det, _size, filename = await self._capture_detect(session)
            pose = await self._robot.get_pose()
            world_x_mm, world_y_mm = model.transform(
                det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=session.anchor["z"]
            )
            await self._recenter_anchor(session, pose, world_x_mm, world_y_mm)
            centered = centered_capture_pose(
                model, await self._robot.get_pose(), (world_x_mm / 1000.0, world_y_mm / 1000.0), session.anchor["z"]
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
        return {
            "ok": True,
            "done": False,
            "locate_stage": session.locate_stage,
            "image_filename": filename,
            "detection": det,
        }

    async def _recenter_anchor(self, session, pose, world_x_mm: float, world_y_mm: float) -> None:
        """锚定对心（issue #1942，重标路径）：按上一代发布模型解算的块心重贴锚——
        法兰平移到块心正上方（return_to_base 自由行程）→ 接触段直线贴块
        （move_selfcheck_line，#125 接触段直线语义）→ 会话锚更新为重贴实测
        GETPOSE（与 start 旁路 record_anchor 同口径）→ 直线脱开（lift_off_line）。
        手贴偏差不再烘进新模型世界系（e 消于源头，推压学习生效前提）；首标无
        模型路径不走此段（e 仍由斜角自检修，#1863）。"""
        hover = replace(pose, x=world_x_mm / 1000.0, y=world_y_mm / 1000.0)
        touch = replace(hover, z=session.anchor["z"])
        await self._motion.return_to_base(hover)
        await self._motion.move_selfcheck_line(touch)
        measured = await self._robot.get_pose()
        old_x, old_y = session.anchor["x"], session.anchor["y"]
        session.anchor["x"], session.anchor["y"], session.anchor["z"] = measured.x, measured.y, measured.z
        await self._motion.lift_off_line(hover)
        self._log(
            "camera_model_anchor_centered",
            f"锚定对心（#1942）：手贴锚 ({old_x * 1000:.1f},{old_y * 1000:.1f})mm → 模型块心重贴 "
            f"({measured.x * 1000:.1f},{measured.y * 1000:.1f})mm"
            f"（修正 {math.hypot(measured.x - old_x, measured.y - old_y) * 1000:.2f}mm，直线贴块/直上）",
        )

    async def _advance_offset(self, session) -> dict:
        """粗定位偏移帧：首帧 + 一个轴向偏移拍一帧；第二帧后解 J 并归中进复检。

        基准位姿 = 接管续跑锚（`session.locate_anchor_pose`，#1872 人工找块后的
        当前位姿）或首帧实测位姿（贴块直上位，现场裁决 2026-09-25：obs 不再回
        示教观察位，偏移帧必须跟首帧基准，否则三点样本位姿-像素对应跳变）。
        """
        base = session.locate_anchor_pose or session.locate_samples[0]["pose"]
        offset = (ROUGH_OFFSET_M, 0.0) if session.locate_stage == STAGE_OFFSET_X else (0.0, ROUGH_OFFSET_M)
        await self._motion.move_sweep(replace(base, x=base.x + offset[0], y=base.y + offset[1]))
        det, size, filename = await self._capture_detect(session)
        pose = await self._robot.get_pose()
        session.locate_samples.append({"pixel": (det["center_u"], det["center_v"]), "pose": pose})
        if session.locate_stage == STAGE_OFFSET_X:
            session.locate_stage = STAGE_OFFSET_Y
            return {
                "ok": True,
                "done": False,
                "locate_stage": session.locate_stage,
                "image_filename": filename,
                "detection": det,
            }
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
        return {
            "ok": True,
            "done": False,
            "locate_stage": session.locate_stage,
            "image_filename": filename,
            "detection": det,
        }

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
                model, pose, (world_x_mm / 1000.0, world_y_mm / 1000.0), session.anchor["z"]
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
        return {
            "ok": True,
            "done": False,
            "locate_stage": session.locate_stage,
            "image_filename": filename,
            "detection": det,
        }

    # ─── 收尾 ───

    async def _finalize(self, session, image_size: tuple[int, int], model, *, filename: str, detection: dict) -> dict:
        """复检通过：记 sweep_base = 当前位姿 + 步长来源标记（sweep 档步长裁决分流，
        issue #773）；步长为自动时反算写回；可达性硬闸。"""
        session.sweep_base_pose = await self._robot.get_pose()
        session.steps_auto = session.grid_step_mm is None
        if session.grid_step_mm is None:
            step_x_mm, step_y_mm = self._auto_steps(session, image_size, model, detection=detection)
            session.grid_step_mm = step_x_mm
            session.grid_step_y_mm = step_y_mm
            self._log(
                "camera_model_auto_step",
                f"步长自动反算（铺满不出画：覆盖上限 {COVER_RADIUS_RATIO:.2%} 图宽/高 + 块感知余量 "
                f"{FRAME_MARGIN_RATIO:.0%} 图宽）：X {step_x_mm:.0f}mm / Y {step_y_mm:.0f}mm",
            )
        scale = float(getattr(self._config, "camera_tier_step_scale", 0.0))
        violations = find_unreachable(
            session.sweep_base_pose,
            session.anchor["z"],
            grid_step_mm=session.grid_step_mm,
            grid_step_y_mm=session.grid_step_y_mm,
            raises_m=session.raises_m,
            shape=session.shape,
            scale=scale,
        )
        if violations:
            max_step = max_grid_step_mm(
                session.sweep_base_pose,
                session.anchor["z"],
                grid_step_mm=session.grid_step_mm,
                raises_m=session.raises_m,
                shape=session.shape,
                grid_step_y_mm=session.grid_step_y_mm,
                scale=scale,
            )
            message = describe_gate_failure(
                violations,
                waypoint=session.waypoint,
                grid_step_mm=session.grid_step_mm,
                grid_step_y_mm=session.grid_step_y_mm,
                max_step_mm=max_step,
            )
            self._log("camera_model_locate_rejected", message)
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

    def _auto_steps(self, session, image_size: tuple[int, int], model, *, detection: dict) -> tuple[float, float]:
        """全方向映射（粗定位 J / 模型局部雅可比）+ 实测块半宽 → 自动步长（mm）。"""
        max_index_x, max_index_y = session.shape.max_indices()
        jacobian = session.locate_jacobian
        try:
            if jacobian is None:
                jacobian = self._model_pixel_jacobian(session, image_size, model)
            return auto_grid_steps_mm(
                jacobian,
                image_size=image_size,
                max_index_x=max_index_x,
                max_index_y=max_index_y,
                block_extent_px=block_half_extents_px(detection),
            )
        except ValueError as exc:
            raise self._session_error(f"步长自动反算失败：{exc}——可手填步长重开会话（issue #734/#771）") from exc

    @staticmethod
    def _model_pixel_jacobian(
        session, image_size: tuple[int, int], model
    ) -> tuple[tuple[float, float], tuple[float, float]]:
        """有模型时的像素对法兰平移雅可比（px/m）：图像中心 ±100px 局部差分得
        「世界/像素」仿射 A，求逆得 J——与粗定位 J 同构（含方向），两路径共用
        同一份全方向步长解算（issue #771，同一功能禁止重复实现）。"""
        width, height = image_size
        center = (width / 2.0, height / 2.0)

        def world_of(pixel: tuple[float, float]) -> tuple[float, float]:
            return model.transform(
                pixel[0], pixel[1], capture_pose=session.sweep_base_pose, plane_touch_z=session.anchor["z"]
            )

        wx0, wy0 = world_of(center)
        wxu, wyu = world_of((center[0] + 100.0, center[1]))
        wxv, wyv = world_of((center[0], center[1] + 100.0))
        # A[i][j] = 像素第 j 轴 +1px 引起的世界第 i 分量变化（m/px）
        affine = np.array(
            [
                [(wxu - wx0) / 100.0 / 1000.0, (wxv - wx0) / 100.0 / 1000.0],
                [(wyu - wy0) / 100.0 / 1000.0, (wyv - wy0) / 100.0 / 1000.0],
            ],
            dtype=np.float64,
        )
        if abs(float(np.linalg.det(affine))) < 1e-18:
            raise ValueError("模型局部仿射奇异，像素→世界换算不可用")
        jacobian = np.linalg.inv(affine)
        return ((float(jacobian[0, 0]), float(jacobian[0, 1])), (float(jacobian[1, 0]), float(jacobian[1, 1])))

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
        # 同色候选消歧（#1884）：雅可比帧间连续 → 上一帧块像素先验；首帧无先验
        # 多检显式报错（对齐归中 _sole_target「期望唯一」语义，不赌面积序）
        prior = session.locate_samples[-1]["pixel"] if session.locate_samples else None
        det = select_calibration_detection(detections, pixel_prior=prior, stage="归中定位")
        detection = {**det, "color": session.color}  # 附颜色供前端识别框渲染
        return detection, (int(width), int(height)), Path(image_path).name


__all__ = [
    "CENTER_TOLERANCE_RATIO",
    "COVER_RADIUS_RATIO",
    "FRAME_MARGIN_RATIO",
    "MAX_RECHECK_ROUNDS",
    "Locator",
    "auto_grid_steps_mm",
    "block_half_extents_px",
    "jacobian_centered_pose",
    "solve_pixel_jacobian",
]
