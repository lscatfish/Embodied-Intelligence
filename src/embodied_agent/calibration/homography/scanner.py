# SPDX-License-Identifier: Apache-2.0
"""单点扫描协作者（issue #841：SweepPointScanner 自 sweep.py 拆出独立成件）。

SweepStep 游标推进与 ReviewFinishStep 复核重扫共用的单点扫描实现；连同其私有的
档步长裁决常量（_FIT_SHRINK / _FIT_MAX_SHRINK_ROUNDS，issue #773 角点实拍验证）
随类迁入本模块——sweep.py 只保留会话数据模型 + 序列步骤 + 服务。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import cv2

from embodied_agent.calibration.homography.capture_utils import (
    capture_for_session,
    detect_frame,
    select_calibration_detection,
)
from embodied_agent.calibration.homography.errors import HomographySessionError, require_robot
from embodied_agent.calibration.homography.locate import (
    FRAME_MARGIN_RATIO,
    ROUGH_OFFSET_M,
    auto_grid_steps_mm,
    block_half_extents_px,
    solve_pixel_jacobian,
)
from embodied_agent.calibration.homography.reachability import tier_step_m

if TYPE_CHECKING:
    from embodied_agent.calibration.homography.sweep import CameraCalibrationSession
    from embodied_agent.config import AppConfig
    from embodied_agent.vision.opencv.detection_service import DetectionService
    from robot_protocol.pose import RobotPose

# 角点实拍验证（issue #773）：自动步长由档中心局部雅可比线性反算，大偏移下透视
# 非线性使角点实际位移超出线性预测（合成斜装场景实测超冲 4%~17%）——线性模型管
# 不到角点，「铺满不出画」硬约束只能靠实拍兜底：逐角点移到位拍帧，块 bbox 连余量
# 须在画内；出画/掉检 → 双轴等比收缩重验。每轮 ×0.9、至多 3 轮（覆盖 ~27% 超冲），
# 仍出画显式报错，不静默放行。
_FIT_SHRINK = 0.9
_FIT_MAX_SHRINK_ROUNDS = 3


class SweepPointScanner:
    """单点扫描协作者：SweepStep 游标推进与 ReviewFinishStep 复核重扫共用的单点实现。

    扫一个点：臂移到当前档网格位姿 → 拍照 → DetectionService 检测 → 合成点对。
    ``index`` 是全局点序号（档 × 档内序号）；缺省按会话游标顺序扫。游标推进只发生在
    ``index=None``（指定 index = 重扫该点，不动游标）；全部档扫完返回 ``done=True``。
    """

    def __init__(
        self,
        *,
        robot,
        motion,
        detection: DetectionService | None,
        config: AppConfig | None,
        get_context: Callable | None,
        log: Callable[[str, str], None],
    ):
        self._robot = robot
        self._motion = motion
        self._detection = detection
        self._config = config
        self._get_context = get_context
        self._log = log

    async def scan(self, session: CameraCalibrationSession, index: int | None = None) -> dict:
        robot = require_robot(self._robot)
        points_per_tier = session.shape.total_points
        total = session.total_points
        idx = index if index is not None else session.tier_index * points_per_tier + session.point_index
        if not 0 <= idx < total:
            raise HomographySessionError(f"点序号越界: {idx}")
        tier_index, local_index = divmod(idx, points_per_tier)

        # 扫点基准 = locate 归中观察位（issue #734；序列守卫保证 sweep 及之后
        # 必已 locate 完成——sweep_base_pose 必设，缺省即内部不变量破坏）
        base = session.sweep_base_pose
        tier_z = base.z + session.raises_m[tier_index]
        scale = float(getattr(self._config, "camera_tier_step_scale", 0.0))
        if scale > 1e-9:
            # 固定倍率覆盖（US23 物理常数进配置）：旧语义零变化，不做档首实测。
            # 目标档显式传参取步长，不借道会话游标（重扫不动游标契约，issue #1041）
            base_x_mm, base_y_mm = session.base_step_xy_mm
            anchor_z = session.anchor["z"]
            step_x_m = tier_step_m(base_x_mm, base.z, anchor_z, session.raises_m, tier_index, scale=scale)
            step_y_m = tier_step_m(base_y_mm, base.z, anchor_z, session.raises_m, tier_index, scale=scale)
        else:
            # 每档步长裁决（issue #773）：档首实测/角点验证，结果缓存于会话
            step_x_m, step_y_m = await self._resolve_tier_steps(session, tier_index, base)
        dx, dy = session.shape.offsets(step_x_m, step_y_m)[local_index]
        await self._motion.move_sweep(replace(base, x=base.x + dx, y=base.y + dy, z=tier_z))
        pose_i = await robot.get_pose()  # 实测位姿：恒等式按实际到达位置合成

        detections, image_size, image_filename, profile_status = await self._capture_frame(session)
        color = session.color
        record = session.records[tier_index][local_index]
        record.image_filename = image_filename
        if detections:
            # 同色候选消歧（#1884）：主点先验就近，印刷框等大杂波不按面积序盲选
            det = select_calibration_detection(detections, image_size=image_size, stage="扫点")
            anchor = session.anchor
            record.confirm(
                det,
                [
                    (anchor["x"] + base.x - pose_i.x) * 1000.0,
                    (anchor["y"] + base.y - pose_i.y) * 1000.0,
                ],
                color,
            )
        else:
            if profile_status == "calibrated":
                fail_reason = (
                    f"使用颜色档案未检测到{color}色块：档案可能已因光照变化失效，"
                    f"请到颜色标定页重采 {session.waypoint} 的{color}色样本"
                )
            else:
                fail_reason = (
                    f"未检测到{color}色块（无颜色档案，使用默认阈值），请确认色块在视野内；"
                    "到颜色标定页完成采样可提升检出率"
                )
            record.mark_skipped(fail_reason)
        done = False
        if index is None:
            session.point_index = local_index + 1
            if session.point_index >= points_per_tier:
                session.point_index = 0
                session.tier_index = tier_index + 1
                if session.tier_index >= len(session.raises_m):
                    done = True
        self._log(
            "camera_model_sweep",
            f"档 {tier_index + 1}/{len(session.raises_m)} 点 {local_index + 1}/{points_per_tier}: {record.status}"
            + (
                f" 像素=({record.pixel_xy[0]:.0f},{record.pixel_xy[1]:.0f})"
                f" 世界=({record.world_xy[0]:.1f},{record.world_xy[1]:.1f})mm"
                if record.status == "confirmed"
                else f"（{record.fail_reason}）"
            ),
        )
        return {
            "ok": True,
            "done": done,
            "index": idx,
            "tier_index": tier_index,
            "status": record.status,
            "pixel_xy": record.pixel_xy,
            "world_xy": record.world_xy,
            "image_filename": record.image_filename,
            "detection": record.detection,
            "fail_reason": record.fail_reason,
            "color_profile": profile_status,
            "collected": session.tier_index * points_per_tier + session.point_index,
            "total": total,
        }

    async def _capture_frame(self, session: CameraCalibrationSession):
        """拍一帧并检测标定色块 → (detections, (图宽, 图高), 文件名, 档案状态)。

        OpenCV 模式：仅档案策略（无档案回退默认）；VM 模式：保持纯默认阈值。
        零检测的失败语义由调用方决定（扫点 = 记 skipped；档首实测 = 显式报错）。
        """
        image_path = await capture_for_session(self._get_context, HomographySessionError)
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise HomographySessionError(f"无法读取图像: {image_path}")
        detections, profile_status = await detect_frame(
            self._detection, image, session.color, session.waypoint, vision_backend=self._config.vision_backend
        )
        height, width = image.shape[:2]
        return detections, (int(width), int(height)), Path(image_path).name, profile_status

    async def _resolve_tier_steps(
        self, session: CameraCalibrationSession, tier_index: int, base: RobotPose
    ) -> tuple[float, float]:
        """档步长裁决（issue #773）：返回该档 (X, Y) 步长（米），结果缓存于
        ``session.measured_tier_steps``（同档重扫单点不重复实测/验证）。

        - 档 0：基准步长直接沿用（locate 收尾已按 #771 机制反算铺满；不叠角点
          验证——首点空检必须保持「记 skipped 继续」的既有语义，issue #94/#129）；
        - 抬高档：档首探针在当档高度实测完整像素雅可比（方向+尺度皆当档实测，
          不借基准档方向）——自动步长会话按当档雅可比重算铺满步长（并过角点验证），
          手填步长会话按实测比例反向放大（ratio < 1 → 步长 = 手填值 ÷ ratio，
          保持像素覆盖；尊重人工覆盖意图，不重算铺满）。
          光心工作高度不定（安装偏移未知且不定），不信法兰高度/焦距常量。
        """
        if tier_index in session.measured_tier_steps:
            return session.measured_tier_steps[tier_index]
        if tier_index == 0:
            step_x_m, step_y_m = tuple(v / 1000.0 for v in session.base_step_xy_mm)
            session.measured_tier_steps[0] = (step_x_m, step_y_m)
            return step_x_m, step_y_m
        jacobian_tier, det0, image_size, ratio = await self._measure_tier_jacobian(session, tier_index, base)
        session.measured_tier_ratios[tier_index] = ratio
        if session.steps_auto:
            max_index_x, max_index_y = session.shape.max_indices()
            try:
                step_x_mm, step_y_mm = auto_grid_steps_mm(
                    jacobian_tier,
                    image_size=image_size,
                    max_index_x=max_index_x,
                    max_index_y=max_index_y,
                    block_extent_px=block_half_extents_px(det0),
                )
            except ValueError as exc:
                raise HomographySessionError(f"档 {tier_index + 1} 步长实测重算失败：{exc}（issue #773）") from exc
            step_x_m, step_y_m = await self._fit_steps_to_frame(
                session, tier_index, base, step_x_mm / 1000.0, step_y_mm / 1000.0
            )
        else:
            # 手填步长：抬高档块像素变小（ratio < 1），保持像素覆盖须反向放大步长
            step_x_m, step_y_m = tuple(v / 1000.0 / ratio for v in session.base_step_xy_mm)
        session.measured_tier_steps[tier_index] = (step_x_m, step_y_m)
        self._log(
            "camera_model_tier_scale",
            f"档 {tier_index + 1} 尺度实测：比例 {ratio:.3f}（相对基准高度实测），"
            f"步长裁决 X {step_x_m * 1000:.0f}mm / Y {step_y_m * 1000:.0f}mm"
            f"（{'自动重算+角点验证' if session.steps_auto else '手填步长按实测比例放大'}）",
        )
        return step_x_m, step_y_m

    async def _measure_tier_jacobian(
        self, session: CameraCalibrationSession, tier_index: int, base: RobotPose
    ) -> tuple[tuple[tuple[float, float], tuple[float, float]], dict, tuple[int, int], float]:
        """档首全量实测（issue #773）：在当档高度、归中观察位 xy 上做 X/Y 各一次已知
        偏移（复用粗定位偏移量 ROUGH_OFFSET_M——同一「光心附近小偏移实测尺度」语义），
        实测当档完整像素雅可比；首次抬升前在 sweep_base 处补测基准高度像素尺度
        （px/m，一会话一次）作档间比例基准。返回 (当档雅可比, 基准帧检测, 图像尺寸,
        比例)。实测帧零检测或比例越物理边界（0.5~2.0）显式报错，不静默退回法兰距离比。"""
        robot = require_robot(self._robot)
        if session.measured_base_px_per_m is None:
            await self._motion.move_sweep(base)
            det_b0, _ = await self._capture_detect_block(session, tier_index, "基准高度基准帧")
            pose_b0 = await robot.get_pose()
            await self._motion.move_sweep(replace(base, x=base.x + ROUGH_OFFSET_M))
            det_b1, _ = await self._capture_detect_block(session, tier_index, "基准高度偏移帧")
            pose_b1 = await robot.get_pose()
            session.measured_base_px_per_m = math.hypot(
                det_b1["center_u"] - det_b0["center_u"], det_b1["center_v"] - det_b0["center_v"]
            ) / (pose_b1.x - pose_b0.x)
        tier_z = base.z + session.raises_m[tier_index]
        center = replace(base, z=tier_z)
        # 三点样本（当档中心 / +X / +Y，记实测位姿）→ 复用粗定位同一雅可比解算
        # （solve_pixel_jacobian，同一功能单点实现）
        await self._motion.move_sweep(center)
        det0, image_size = await self._capture_detect_block(session, tier_index, "基准帧")
        samples = [{"pixel": (det0["center_u"], det0["center_v"]), "pose": await robot.get_pose()}]
        await self._motion.move_sweep(replace(center, x=center.x + ROUGH_OFFSET_M))
        det_x, _ = await self._capture_detect_block(session, tier_index, "X 偏移帧")
        samples.append({"pixel": (det_x["center_u"], det_x["center_v"]), "pose": await robot.get_pose()})
        await self._motion.move_sweep(replace(center, y=center.y + ROUGH_OFFSET_M))
        det_y, _ = await self._capture_detect_block(session, tier_index, "Y 偏移帧")
        samples.append({"pixel": (det_y["center_u"], det_y["center_v"]), "pose": await robot.get_pose()})
        try:
            jacobian_tier = solve_pixel_jacobian(samples)
        except ValueError as exc:
            raise HomographySessionError(f"档 {tier_index + 1} 尺度实测样本不可解：{exc}（issue #773）") from exc
        ratio = math.hypot(jacobian_tier[0][0], jacobian_tier[1][0]) / session.measured_base_px_per_m
        if not 0.5 <= ratio <= 2.0:
            raise HomographySessionError(
                f"档 {tier_index + 1} 尺度实测比例异常（{ratio:.2f}，物理范围 0.5~2.0）"
                "——疑似实测帧误检，请确认视野内只有标定块后重扫该点（issue #773）"
            )
        return jacobian_tier, det0, image_size, ratio

    async def _fit_steps_to_frame(
        self,
        session: CameraCalibrationSession,
        tier_index: int,
        base: RobotPose,
        step_x_m: float,
        step_y_m: float,
    ) -> tuple[float, float]:
        """角点实拍验证（issue #773）：逐角点移到位拍帧，块 bbox 连余量
        （FRAME_MARGIN_RATIO × 图宽，与 locate 余量口径一致）须在画内；出画/掉检
        → 双轴等比收缩 ×_FIT_SHRINK 重验，至多 _FIT_MAX_SHRINK_ROUNDS 轮仍出画
        显式报错（不静默放行）。块被画面裁切时可见轮廓 bbox 必贴画面边缘、余量
        检查必失败，故部分出画也能可靠识别。形状须有对角点（start 闸拦截，
        issue #1295）。"""
        tier_z = base.z + session.raises_m[tier_index]
        corners = session.shape.diagonal_corners()
        if not corners:
            # 契约防线（issue #1295）：无对角点形状已由 sweep.start 闸拦截（公开接口
            # 不可达）；此防御把「形状须有对角点」固化为显式报错而非静默跳过验证。
            raise HomographySessionError(f"形状 {session.shape.name} 无对角点，角点验证契约不覆盖（issue #1295）")
        for attempt in range(_FIT_MAX_SHRINK_ROUNDS + 1):
            out_corner = None
            for dx, dy in corners:
                pose = replace(base, x=base.x + dx * step_x_m, y=base.y + dy * step_y_m, z=tier_z)
                await self._motion.move_sweep(pose)
                detections, image_size, _filename, _status = await self._capture_frame(session)
                if detections:
                    det = select_calibration_detection(detections, image_size=image_size, stage="档首步长实测")
                    extent_u, extent_v = block_half_extents_px(det)
                    width, height = image_size
                    margin = FRAME_MARGIN_RATIO * width
                    if (
                        margin <= det["center_u"] - extent_u
                        and det["center_u"] + extent_u <= width - margin
                        and margin <= det["center_v"] - extent_v
                        and det["center_v"] + extent_v <= height - margin
                    ):
                        continue
                out_corner = (dx, dy)
                break
            if out_corner is None:
                return step_x_m, step_y_m
            if attempt < _FIT_MAX_SHRINK_ROUNDS:
                step_x_m *= _FIT_SHRINK
                step_y_m *= _FIT_SHRINK
                self._log(
                    "camera_model_tier_fit",
                    f"档 {tier_index + 1} 角点({out_corner[0]:+.0f},{out_corner[1]:+.0f})出画/掉检，"
                    f"步长等比收缩 ×{_FIT_SHRINK}（第 {attempt + 1} 轮）",
                )
        raise HomographySessionError(
            f"档 {tier_index + 1} 角点验证收缩 {_FIT_MAX_SHRINK_ROUNDS} 轮后仍出画"
            "——请手填更小步长重开会话（issue #773）"
        )

    async def _capture_detect_block(self, session: CameraCalibrationSession, tier_index: int, frame_label: str):
        """档首实测帧：拍照 + 检测，零检测显式报错（issue #773，不静默退回距离比）。"""
        detections, image_size, _filename, _status = await self._capture_frame(session)
        if not detections:
            raise HomographySessionError(
                f"档 {tier_index + 1} 尺度实测{frame_label}未检测到{session.color}色块"
                "——请确认色块在视野内后重扫该点（issue #773）"
            )
        return select_calibration_detection(detections, image_size=image_size, stage="扫点"), image_size


__all__ = ["SweepPointScanner"]
