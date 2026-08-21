"""光心归中（issue #670 期 2）：归中数学原语（纯函数）+ OpticalCentering 服务对象。

光心处畸变≈0、透视视差≈0、单应最准——把关键测量永远放进模型最优区。两个消费方：

- 标定会话（calibration/homography_sweep._anchor）：anchor 确认后自动以
  「归中观察位」为扫点基准（零新增用户操作，首次标定走机械偏移 fallback）；
- 任务 2 归中双拍精拍（issue #673，期 5）：OpticalCentering.reobserve_centered
  粗拍定位 → 移位对光心 → 精拍复测（本期只落地 + 单测，不接任务流）。
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from embodied_agent.vision.opencv.camera_model import GlobalCameraModel
from robot_protocol.pose import RobotPose


def centered_capture_pose(
    model: GlobalCameraModel | None,
    base_pose: RobotPose,
    target_xy_m: tuple[float, float],
    plane_touch_z_m: float,
    *,
    camera_offset_xy_m: tuple[float, float] = (0.0, 0.0),
) -> RobotPose:
    """给定目标世界 xy（米），算让光轴对准它的观察位姿（归中数学原语，一步到位不迭代）。

    只改 x/y——观察位姿态族不变（z 与四元数原样保留，扫点档位/接触高度语义不动）：

    - 有模型：footprint = model.optical_footprint_xy(base_pose, plane_touch_z)
      （世界 mm，内部换米），new.xy = base.xy + (target − footprint)；
    - 无模型（首次标定）：footprint ≈ base.xy + Rz(base.rz)·camera_offset_xy_m
      （相机-法兰机械安装偏移，复用 config 既有 camera_to_suction_* 键族）。
      残余几 mm 对扫点无影响——归中是「块落画面中部」，不是精密对准。
    """
    if model is not None:
        footprint_x_mm, footprint_y_mm = model.optical_footprint_xy(base_pose, plane_touch_z_m)
        footprint_xy_m = (footprint_x_mm / 1000.0, footprint_y_mm / 1000.0)
    else:
        rz = base_pose.rz
        cos_rz, sin_rz = math.cos(rz), math.sin(rz)
        offset_x, offset_y = camera_offset_xy_m
        footprint_xy_m = (
            base_pose.x + offset_x * cos_rz - offset_y * sin_rz,
            base_pose.y + offset_x * sin_rz + offset_y * cos_rz,
        )
    return replace(
        base_pose,
        x=base_pose.x + target_xy_m[0] - footprint_xy_m[0],
        y=base_pose.y + target_xy_m[1] - footprint_xy_m[1],
    )


class OpticalCenteringError(Exception):
    """归中失败：无模型 / 目标不唯一——错误该抛就抛，不兜底（调用方显式处理）。"""


@dataclass(frozen=True)
class CenteringResult:
    """归中复测产出：精拍结果 + 归中位姿 + 移位量。"""

    detection: dict  # 精拍检测结果（检测服务输出同构 dict：center_u/center_v/...）
    centered_pose: RobotPose  # 归中观察位姿（精拍所在位姿）
    shift_xy_m: tuple[float, float]  # 相对 base_pose 的移位量（米）


class OpticalCentering:
    """光心归中服务对象（issue #670 期 2 落地；期 5 接任务 2 并加配置开关）。

    依赖经构造注入：move（归中移动 callable）、model_provider（当前生效全局
    相机模型提供者，返回 None = 未标定）。detect 为 reobserve_centered 的
    调用方注入检测 callable（找块/找槽/复检同一形态），签名
    ``async (waypoint) -> list[检测 dict]``——在当前臂位姿拍照检测，
    waypoint 是颜色档案上下文点位名。
    """

    def __init__(
        self,
        *,
        move: Callable[[RobotPose], Awaitable[None]],
        model_provider: Callable[[], GlobalCameraModel | None],
        camera_offset_xy_m: tuple[float, float] = (0.0, 0.0),
    ):
        self._move = move
        self._model_provider = model_provider
        self._camera_offset_xy_m = camera_offset_xy_m

    async def reobserve_centered(
        self,
        detect: Callable[[str], Awaitable[list[dict]]],
        base_pose: RobotPose,
        *,
        plane_touch_z_m: float,
        waypoint: str = "",
    ) -> CenteringResult:
        """粗拍定位 → 移位使目标对光心 → 精拍复测（粗拍在 base_pose、精拍在归中位）。

        粗拍/精拍检测到零个或多个目标 → 抛 OpticalCenteringError 原样交给调用方
        （不兜底、不静默回退）；无已发布模型（首次标定场景）同样显式报错——
        首次标定的归中走会话内 anchor 归中（机械偏移 fallback），不经本方法。
        """
        model = self._model_provider()
        if model is None:
            raise OpticalCenteringError("光心归中需要已发布的全局相机模型")
        coarse = self._sole_target(await detect(waypoint), "粗拍")
        world_x_mm, world_y_mm = model.transform(
            coarse["center_u"],
            coarse["center_v"],
            capture_pose=base_pose,
            plane_touch_z=plane_touch_z_m,
        )
        centered = centered_capture_pose(
            model,
            base_pose,
            (world_x_mm / 1000.0, world_y_mm / 1000.0),
            plane_touch_z_m,
            camera_offset_xy_m=self._camera_offset_xy_m,
        )
        await self._move(centered)
        fine = self._sole_target(await detect(waypoint), "精拍")
        return CenteringResult(
            detection=fine,
            centered_pose=centered,
            shift_xy_m=(centered.x - base_pose.x, centered.y - base_pose.y),
        )

    @staticmethod
    def _sole_target(detections: list[dict], stage: str) -> dict:
        if not detections:
            raise OpticalCenteringError(f"{stage}未检测到目标，归中中止")
        if len(detections) > 1:
            raise OpticalCenteringError(f"{stage}检测到 {len(detections)} 个目标（期望唯一），归中中止")
        return detections[0]


__all__ = ["CenteringResult", "OpticalCentering", "OpticalCenteringError", "centered_capture_pose"]
