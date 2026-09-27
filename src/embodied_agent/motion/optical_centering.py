# SPDX-License-Identifier: Apache-2.0
"""光心归中（issue #670 期 2 / #673 期 5）：归中数学原语（纯函数）+ OpticalCentering
服务对象 + 任务测量双拍适配层（CenteredMeasurement）。

光心处畸变≈0、透视视差≈0、单应最准——把关键测量永远放进模型最优区。消费方：

- 标定会话归中定位步（calibration/homography/locate.py，issue #734，ADR 0024）：
  有模型时一步归中 + 拍照复检迭代修正；首标无模型改走 3 点粗定位雅可比（不再
  用机械偏移盲猜）——无模型 fallback 分支保留为原语契约（生产暂无调用方）；
- 任务 2 归中双拍精拍（issue #673，期 5）：CenteredMeasurement 把三处测量调用点
  （源区找块 / 目标区找槽 / 落槽复检）统一接入
  OpticalCentering.reobserve_centered——粗拍定位 → 移位对光心 → 精拍取业务结果；
  配置开关 ``task_optical_centering_enabled``（默认开，热读）：开=精度优先，
  关=竞速单拍保节拍。
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.vision.surface_geometry import (
    ObservationSurface,
    SupportFootprint,
    SurfaceMeasurement,
    TaskGeometry,
)
from robot_protocol.pose import RobotPose

if TYPE_CHECKING:
    from embodied_agent.config import AppConfig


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


# 双拍前提缺失的原因文案：模型未发布（VM 后端/未标定）——三入口共用
_MODEL_MISSING = "未发布全局相机模型（VM 后端或未标定）"

# 复检期望位先验门（issue #1889）：放置与复检仅隔数秒，期望位是新鲜真值
# （PickTarget 刚按它执行）；粗拍候选离期望超本门只可能是同色托盘槽/贴边
# 截断误检（实测假候选 114mm = 两托盘间距，与块无关），归中目标改按期望位，
# 由精拍在期望位画面中心复检定论。只用于复检类测量——找块不启用（源区块
# 可合法远离任何档案位），找槽不启用（板被重摆是 board_follow 的本职场景，
# 槽先验过期是常态而非误检）。
_RECHECK_EXPECTED_PLAUSIBILITY_M = 0.05


class OpticalCenteringError(Exception):
    """归中失败：无模型 / 目标不唯一——错误该抛就抛，不兜底（调用方显式处理）。

    stage（issue #673 期 5）：失败发生的拍摄阶段——"粗拍"/"精拍"，无模型等
    前置失败为空串。调用方据此区分「粗拍找不到 = 原样透传现有失败路径」与
    「精拍丢目标 = 归中异常显式报错」，不靠消息文本匹配。
    """

    def __init__(self, message: str, *, stage: str = "") -> None:
        super().__init__(message)
        self.stage = stage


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
            raise OpticalCenteringError(f"{stage}未检测到目标，归中中止", stage=stage)
        if len(detections) > 1:
            raise OpticalCenteringError(f"{stage}检测到 {len(detections)} 个目标（期望唯一），归中中止", stage=stage)
        return detections[0]


class CenteredMeasurement:
    """任务测量双拍适配服务（issue #673 期 5）：三处测量调用点统一走归中双拍。

    把 VisionService 高阶测量（find_block_detailed / find_tray_detailed /
    measure_placement / confirm_placed）适配到 reobserve_centered 的 detect
    形态：detect = 现行选择管线原样跑一遍，返回选中候选的像素 dict
    （0 或 1 个）——选择、消歧、排除全部复用既有管线，本层零检测逻辑。

    模式（配置开关 ``task_optical_centering_enabled``，热读，默认开）：

    - 开（且已发布全局相机模型 + 平面存档齐备）：粗拍定位 → 归中移位（只改
      xy，观察位姿态族不动）→ 精拍取业务结果（xy/angle 来自精拍帧）；
    - 关 / 前提缺失（VM 后端、模型未发布、平面未存档）：现状单拍原路径，
      行为与未接线（None 边界）完全一致——前提缺失是能力边界声明，不是
      对已发起归中失败的兜底。

    失败语义（禁止兜底）：

    - 粗拍选择失败（零目标/选中为空）→ 返回该帧选择结果，由调用方原样
      走现有失败路径（视觉搜索恢复 / BLOCK_NOT_FOUND / recheck_missed 等）；
    - 精拍丢目标（移位后检测不到）→ 返回精拍空帧结果（find 类）或降级
      粗拍结果（复检类，粗拍候选已过期望先验门），并留痕日志。旧设计
      「精拍丢 = 归中把目标弄丢 = 模型/机械异常，显式上抛」在 2026-09-27
      被实机证伪：粗拍命中后归中移位失检的实测成因是颜色档案窗口随
      照明/机位漂移（同色同档案一机位在窗、另一机位出窗），raise 会绕过
      调用方的搜索恢复链把整步炸掉（业务第 4 步单发死亡实锤）——精拍空
      是诚实的「此刻此处检不到」，交由既有失败/恢复路径换点位重试。
      不回退粗拍结果当业务输出的旧红线保留：find 类返回的是精拍空帧
      （selected=None），不是粗拍旧值。
    - 复检期望位先验门（issue #1889）：粗拍选中候选离期望超
      ``_RECHECK_EXPECTED_PLAUSIBILITY_M`` 时判候选不可信（同色托盘槽/
      贴边截断误检，2026-09-21 实测假候选 114mm），归中目标改按期望位——
      精拍在期望位画面中心复检定论，块在则测得真值，块不在则诚实
      not_detected。**精拍候选同样过门**（2026-09-27 紫块事故：精拍选中
      82mm 外同色槽冒充落块 → 复检误判 82mm 超差）——精拍选中候选离期望
      超门判误检弃用：粗拍可信时降级粗拍结果；粗拍也是远候选（已改道）时
      两帧都没看到期望位的块，按未检出处理（2026-09-28 蓝块 84.6mm 事故
      补完——旧序把远候选当测量谎报超差）。找块/找槽/表面找块不启用。

    日志 ``task_optical_centering``：粗拍位置 → 归中移位量 → 精拍位置
    （学习样本证据链可追溯），log 缝为 ``(action, message)``，模块名归调用方
    （agent / placement_compensation）。

    粗拍平面口径（归中只求"目标落画面中部"，毫米级近似即可，精拍结果的
    平面仍由检测管线自己的语义决定）：找块 = 台面存档 + 块高（块顶）；
    找槽 = 槽底存档；落槽复检 = 落槽块顶已知平面（槽底存档 + 块高，
    2026-09-25 红块事故——旧槽底口径差一个块高，块顶在精拍帧系统性偏轴，
    估高失真经偏轴视差漏进 xy）。

    装配说明（规范 §3.2/§4「依赖经构造注入」的轻量装配例外）：本服务在
    ``_reobserve`` 内**每次测量现造** ``OpticalCentering``——其 move 依赖必须
    绑定**调用期**的 motion flow（Task2Motion 每任务一个、补偿会话每会话一个，
    在 CenteredMeasurement 构造期尚不存在，无法静态注入）；OpticalCentering
    无状态且构造零成本，且它是单一已知实现而非「实现挑选」——不构成消费方
    私自挑选实现，组合根职责（本服务本身的装配）不受影响。
    """

    def __init__(
        self,
        *,
        robot,
        vision,
        config: AppConfig | None = None,
        log: Callable[[str, str], None] | None = None,
    ) -> None:
        self._robot = robot
        self._vision = vision
        self._config = config
        self._log_cb = log

    # ─── 三处测量入口（方法名/参数形态镜像 VisionService，多一个 motion） ───

    async def find_block(
        self,
        color: str,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
        motion=None,
    ):
        """源区找块（粗拍定位 → 归中 → 精拍取 xy/angle）；不可用/关闭时现状单拍。"""
        top_touch = self._vision.block_top_touch_z()
        if self._double_shot_ready(top_touch is not None):
            return await self._find_centered(
                "找块",
                lambda pose: self._vision.find_block_detailed(
                    color, pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
                ),
                waypoint=waypoint,
                plane_touch_z_m=top_touch,
                area="source",
                motion=motion,
            )
        if self._switch_on():
            self._log_unavailable("找块", "台面存档或块高缺失")
        pose = await self._robot.get_pose()
        return await self._vision.find_block_detailed(
            color, pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
        )

    async def find_tray(
        self,
        color: str,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
        motion=None,
    ):
        """目标区找槽；平面口径 = 槽底存档（与找槽解算同平面，粗拍复现精确定位）。"""
        slot_floor = self._vision.slot_floor_touch_z()
        if self._double_shot_ready(slot_floor is not None):
            return await self._find_centered(
                "找槽",
                lambda pose: self._vision.find_tray_detailed(
                    color, pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
                ),
                waypoint=waypoint,
                plane_touch_z_m=slot_floor,
                area="target",
                motion=motion,
            )
        if self._switch_on():
            self._log_unavailable("找槽", "槽底存档缺失")
        pose = await self._robot.get_pose()
        return await self._vision.find_tray_detailed(
            color, pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
        )

    async def measure_placement(
        self,
        block_color: str,
        *,
        waypoint: str,
        expected_xy: tuple[float, float],
        motion=None,
    ):
        """落槽复检（归中目标 = 期望槽位附近的实测最近块）；失败语义同上。

        归中平面 = 落槽块顶已知平面（槽底存档 + 块高，2026-09-25 红块事故——旧
        槽底口径差一个块高，块顶在精拍帧系统性偏轴 3.5~17mm，估高失真经此漏进
        xy）；存档缺省降级回槽底口径。
        """
        slot_floor = self._vision.slot_floor_touch_z()
        block_top = self._vision.slot_block_top_touch_z()
        centering_plane = block_top if block_top is not None else slot_floor
        if not self._double_shot_ready(slot_floor is not None):
            if self._switch_on():
                self._log_unavailable("复检", "槽底存档缺失")
            pose = await self._robot.get_pose()
            return await self._vision.measure_placement(block_color, pose, waypoint=waypoint, expected_xy=expected_xy)
        shots: list = []
        state: dict = {}

        async def detect(wp: str) -> list[dict]:
            pose = await self._robot.get_pose()
            measurement = await self._vision.measure_placement(block_color, pose, waypoint=wp, expected_xy=expected_xy)
            shots.append(measurement)
            state["latest"] = measurement
            if measurement.measured is None or measurement.pixel is None:
                return []
            if (
                math.hypot(measurement.measured.x - expected_xy[0], measurement.measured.y - expected_xy[1])
                > _RECHECK_EXPECTED_PLAUSIBILITY_M
            ):
                if len(shots) == 1:
                    state["prior_redirect"] = True  # 粗拍候选离期望超先验门，归中目标改期望位（#1889）
                else:
                    # 精拍选中候选仍超门 = 误检冒充落块（2026-09-27 紫块 82mm 事故），弃用
                    state["fine_far_reject"] = True
                    return []
                return [self._expected_pixel(pose, expected_xy, centering_plane)]
            return [measurement.pixel]

        try:
            outcome = await self._reobserve(
                detect, waypoint=waypoint, plane_touch_z_m=centering_plane, area="target", motion=motion
            )
        except OpticalCenteringError as exc:
            if state.get("fine_far_reject") and state.get("prior_redirect"):
                # 粗拍远候选改道期望位后，精拍（期望位居中画面）仍只有远处同色物：
                # 两帧都没看到期望位的块——误检不冒充落块，诚实 not_detected。
                # 2026-09-28 蓝块 84.6mm 事故补完：旧序 prior_redirect 先短路返回被
                # 污染的精拍远候选（谎报 position_out_of_tolerance），本分支成死代码
                self._log_cb_call("复检: 精拍候选离期望超先验门，判同色误检弃用，按未检出处理")
                return replace(state["latest"], measured=None, distance_m=None, pixel=None, failure="not_detected")
            if exc.stage != "精拍" or state.get("prior_redirect"):
                if exc.stage == "粗拍" or state.get("prior_redirect"):
                    # 粗拍双帧皆空原样透传；先验门改道后精拍为空 = 期望位没有块，
                    # 是诚实 not_detected（走既有失败/恢复路径），不是归中异常
                    return state["latest"]
                raise  # 装配错误（stage 空 = motion 未接线）等前置失败：显式上抛
            if state.get("fine_far_reject"):
                self._log_cb_call("复检: 精拍候选离期望超先验门，判同色误检弃用，降级粗拍结果")
            else:
                self._log_fine_miss("复检")
            return shots[0]  # 精拍丢/误检且粗拍候选在期望门内：降级粗拍（单拍精度），不炸步
        if state.get("prior_redirect") and self._log_cb is not None:
            self._log_cb(
                "task_optical_centering",
                "复检: 粗拍候选离期望超先验门，疑似同色托盘槽/贴边截断误检，已按期望位归中复检",
            )
        self._log_centering("复检", _xy_of(shots[0].measured), outcome, _xy_of(shots[-1].measured))
        return state["latest"]

    async def confirm_placed(
        self,
        tray_color: str,
        *,
        waypoint: str,
        block_color: str | None = None,
        expected_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
        motion=None,
    ) -> bool:
        """生产放置确认（复测）：可双拍时走归中落槽测量，否则委托 VisionService 原路径。

        分支谓词镜像 VisionService.confirm_placed 的「OpenCV 后端 + 块色 + 期望
        槽位 → 落槽测量」分支（本层再加开关与归中前提）；VM 后端/缺期望值保持旧口径。
        """
        if (
            block_color is not None
            and expected_xy is not None
            and self._double_shot_ready(self._vision.slot_floor_touch_z() is not None)
        ):
            measurement = await self.measure_placement(
                block_color, waypoint=waypoint, expected_xy=expected_xy, motion=motion
            )
            return measurement.failure is None
        pose = await self._robot.get_pose()
        return await self._vision.confirm_placed(
            tray_color,
            pose,
            waypoint=waypoint,
            block_color=block_color,
            expected_xy=expected_xy,
            exclude_near=exclude_near,
        )

    # ─── 等高任务几何表面入口（issue #1813 工包 C）：粗拍 → 归中 → 精拍，表面解算 ───

    async def find_on_surface(
        self,
        color: str,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
        motion=None,
    ):
        """表面定位（粗拍 → 归中 → 精拍，issue #1813）：xy/angle 来自精拍帧表面解算。

        归中平面口径 = geometry.contact_z(surface)（检测与归中共用同一表面，比
        旧「台面+块高」估高口径更一致）；每帧实际 get_pose（不把归中命令目标
        位姿当曝光真值）；粗拍空帧原位最多重拍一次；精拍丢目标显式报错；
        geometry 指纹中途变化由 backend 指纹闸上浮（不兜底）。开关关 = 单拍。
        """
        if self._double_shot_ready(True):
            return await self._find_surface_centered(
                color,
                waypoint=waypoint,
                geometry=geometry,
                surface=surface,
                hint_xy=hint_xy,
                exclude_near=exclude_near,
                motion=motion,
            )
        pose = await self._robot.get_pose()
        return await self._vision.find_block_on_surface(
            color,
            pose,
            waypoint=waypoint,
            geometry=geometry,
            surface=surface,
            hint_xy=hint_xy,
            exclude_near=exclude_near,
        )

    async def measure_on_surface(
        self,
        color: str,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        expected_xy: tuple[float, float],
        support: SupportFootprint | None = None,
        reference_angle_deg: float | None = None,
        motion=None,
    ) -> SurfaceMeasurement:
        """表面复检（与 measure_block_on_surface 同形，issue #1813）。

        归中目标 = 期望点附近的最近块；粗拍失败原样透传（measure 内部已有
        双帧复核）；精拍丢目标 OpticalCenteringError 显式上浮。
        """
        if not self._double_shot_ready(True):
            pose = await self._robot.get_pose()
            return await self._vision.measure_block_on_surface(
                color,
                pose,
                waypoint=waypoint,
                geometry=geometry,
                surface=surface,
                expected_xy=expected_xy,
                support=support,
                reference_angle_deg=reference_angle_deg,
            )
        state: dict = {}
        shots: list = []
        contact_z = geometry.contact_z(surface)

        async def detect(wp: str) -> list[dict]:
            pose = await self._robot.get_pose()
            measurement = await self._vision.measure_block_on_surface(
                color,
                pose,
                waypoint=wp,
                geometry=geometry,
                surface=surface,
                expected_xy=expected_xy,
                support=support,
                reference_angle_deg=reference_angle_deg,
            )
            shots.append(measurement)
            state["latest"] = measurement
            if measurement.selected is None or measurement.pixel is None:
                return []
            if (
                math.hypot(measurement.selected.x - expected_xy[0], measurement.selected.y - expected_xy[1])
                > _RECHECK_EXPECTED_PLAUSIBILITY_M
            ):
                if len(shots) == 1:
                    state["prior_redirect"] = True  # 粗拍候选不可信，归中目标改期望位（#1889）
                else:
                    # 精拍选中候选仍超门 = 误检冒充落块（2026-09-27 紫块 82mm 事故），弃用
                    state["fine_far_reject"] = True
                    return []
                return [self._expected_pixel(pose, expected_xy, contact_z)]
            return [measurement.pixel]

        try:
            outcome = await self._reobserve(
                detect,
                waypoint=waypoint,
                plane_touch_z_m=contact_z,
                area=_surface_area(surface),
                motion=motion,
            )
        except OpticalCenteringError as exc:
            if state.get("fine_far_reject") and state.get("prior_redirect"):
                # 粗拍远候选改道期望位后，精拍（期望位居中画面）仍只有远处同色物：
                # 两帧都没看到期望位的块——误检不冒充落块，诚实 not_detected。
                # 2026-09-28 蓝块 84.6mm 事故补完：旧序 prior_redirect 先短路返回被
                # 污染的精拍远候选（谎报 position_out_of_tolerance），本分支成死代码
                self._log_cb_call("表面复检: 精拍候选离期望超先验门，判同色误检弃用，按未检出处理")
                return replace(
                    state["latest"],
                    selected=None,
                    pixel=None,
                    distance_m=None,
                    assessment=None,
                    failure="not_detected",
                )
            if exc.stage != "精拍" or state.get("prior_redirect"):
                if exc.stage == "粗拍" or state.get("prior_redirect"):
                    # 粗拍双帧皆空原样透传；先验门改道后精拍为空 = 期望位没有块，
                    # 是诚实 not_detected（走既有失败/恢复路径），不是归中异常
                    return state["latest"]
                raise  # 装配错误（stage 空 = motion 未接线）等前置失败：显式上抛
            if state.get("fine_far_reject"):
                self._log_cb_call("表面复检: 精拍候选离期望超先验门，判同色误检弃用，降级粗拍结果")
            else:
                self._log_fine_miss("表面复检")
            return shots[0]  # 精拍丢/误检且粗拍候选在期望门内：降级粗拍（单拍精度），不炸步
        if state.get("prior_redirect") and self._log_cb is not None:
            self._log_cb(
                "task_optical_centering",
                "表面复检: 粗拍候选离期望超先验门，疑似同色托盘槽/贴边截断误检，已按期望位归中复检",
            )
        self._log_centering("表面复检", _xy_of(shots[0].selected), outcome, _xy_of(shots[-1].selected))
        return state["latest"]

    async def _find_surface_centered(
        self,
        color: str,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        hint_xy: tuple[float, float] | None,
        exclude_near: list[tuple[float, float]] | None,
        motion,
    ):
        """表面找块双拍：detect = 表面定位管线 + 选中候选像素；粗拍空帧原位重拍一次。"""
        shots: list = []
        state: dict = {}

        async def find_at(pose) -> None:
            result = await self._vision.find_block_on_surface(
                color,
                pose,
                waypoint=waypoint,
                geometry=geometry,
                surface=surface,
                hint_xy=hint_xy,
                exclude_near=exclude_near,
            )
            shots.append(result)
            state["latest"] = result

        async def detect(wp: str) -> list[dict]:
            await find_at(await self._robot.get_pose())
            selected = _selected_candidate(state["latest"])
            if selected is not None and selected.pixel is not None:
                return [selected.pixel]
            if len(shots) == 1:
                # 粗拍空帧：原位最多重拍一次（新帧重新 get_pose，不用命令目标位姿）
                await find_at(await self._robot.get_pose())
                selected = _selected_candidate(state["latest"])
                if selected is not None and selected.pixel is not None:
                    return [selected.pixel]
            return []

        try:
            outcome = await self._reobserve(
                detect,
                waypoint=waypoint,
                plane_touch_z_m=geometry.contact_z(surface),
                area=_surface_area(surface),
                motion=motion,
            )
        except OpticalCenteringError as exc:
            if exc.stage == "粗拍":
                return state["latest"]  # 粗拍两帧皆空：该帧结果原样透传现有失败路径
            if exc.stage != "精拍":
                raise  # 装配错误（stage 空 = motion 未接线）等前置失败：显式上抛
            self._log_fine_miss("表面找块")
            return state["latest"]  # 精拍空帧结果（selected=None）：交由调用方站搜索恢复
        self._log_centering(
            "表面找块", _xy_of(_selected_candidate(shots[0])), outcome, _xy_of(_selected_candidate(shots[-1]))
        )
        return state["latest"]

    # ─── 内部 ───

    def _expected_pixel(self, pose: RobotPose, expected_xy: tuple[float, float], plane_touch_z_m: float) -> dict:
        """期望位世界坐标 → 当前位姿像素（复检先验门的归中目标，issue #1889）。

        消费方 reobserve_centered 只读 center_u/center_v 反解世界坐标再归中，
        等价于「归中目标 = 期望位」；面积/角点等检测字段与归中无关，不给。
        """
        model = self._vision.effective_model()
        u, v = model.world_to_pixel(
            expected_xy[0] * 1000.0,
            expected_xy[1] * 1000.0,
            capture_pose=pose,
            plane_touch_z=plane_touch_z_m,
        )
        return {"center_u": float(u), "center_v": float(v)}

    def _switch_on(self) -> bool:
        """配置开关热读（缺省 config 视为开，与既有热读配置项同款口径）。"""
        return bool(getattr(self._config, "task_optical_centering_enabled", True))

    def _model_ready(self) -> bool:
        """已发布全局相机模型（VM 后端/未标定 = 双拍结构性不可用）。"""
        return self._vision.effective_model() is not None

    def _double_shot_ready(self, plane_ok: bool) -> bool:
        """双拍前提齐备：开关开 + 模型在 + 本入口的平面口径齐备（plane_ok 由入口给出）。"""
        return self._switch_on() and self._model_ready() and plane_ok

    async def _find_centered(
        self,
        label: str,
        find_at,
        *,
        waypoint: str,
        plane_touch_z_m: float,
        area: Literal["source", "target"],
        motion,
    ):
        """找块/找槽共形双拍：detect = 选择管线 + 选中候选像素 dict。"""
        shots: list = []
        state: dict = {}

        async def detect(wp: str) -> list[dict]:
            result = await find_at(await self._robot.get_pose())
            shots.append(result)
            state["latest"] = result
            selected = _selected_candidate(result)
            if selected is None or selected.pixel is None:
                return []
            return [selected.pixel]

        try:
            outcome = await self._reobserve(
                detect, waypoint=waypoint, plane_touch_z_m=plane_touch_z_m, area=area, motion=motion
            )
        except OpticalCenteringError as exc:
            if exc.stage == "粗拍":
                return state["latest"]  # 粗拍选择失败：该帧结果原样透传现有失败路径
            if exc.stage != "精拍":
                raise  # 装配错误（stage 空 = motion 未接线）等前置失败：显式上抛
            self._log_fine_miss(label)
            return state["latest"]  # 精拍空帧结果（selected=None）：交由调用方搜索恢复链换点位重试
        self._log_centering(
            label, _xy_of(_selected_candidate(shots[0])), outcome, _xy_of(_selected_candidate(shots[-1]))
        )
        return state["latest"]

    async def _reobserve(
        self,
        detect: Callable[[str], Awaitable[list[dict]]],
        *,
        waypoint: str,
        plane_touch_z_m: float,
        area: Literal["source", "target"],
        motion,
    ) -> CenteringResult:
        """发起双拍：OpticalCentering 按当前 motion flow 装配（move 走归中微移语义）。

        归中失败原样上抛（stage 区分粗拍/精拍，由入口决定透传还是显式报错）；
        motion 为归中移位的必需要接线（未传 = 装配错误，显式报错）。per-call
        现造 OpticalCentering 的理由见类 docstring「装配说明」（move 绑定调用期
        flow，无法静态注入；无状态零成本，非实现挑选）。
        """
        if motion is None:
            raise OpticalCenteringError("归中双拍需要 motion flow（move_to_centered_observation）")
        base_pose = await self._robot.get_pose()
        centering = OpticalCentering(
            move=lambda pose: motion.move_to_centered_observation(pose, area=area),
            model_provider=self._vision.effective_model,
        )
        return await centering.reobserve_centered(detect, base_pose, plane_touch_z_m=plane_touch_z_m, waypoint=waypoint)

    def _log_centering(self, label: str, coarse_xy, outcome: CenteringResult, fine_xy) -> None:
        if self._log_cb is None or coarse_xy is None or fine_xy is None:
            return
        shift_x_mm, shift_y_mm = outcome.shift_xy_m[0] * 1000.0, outcome.shift_xy_m[1] * 1000.0
        self._log_cb(
            "task_optical_centering",
            f"{label}: 粗拍 ({coarse_xy[0] * 1000:.1f},{coarse_xy[1] * 1000:.1f})mm → "
            f"归中移位 ({shift_x_mm:+.1f},{shift_y_mm:+.1f})mm → "
            f"精拍 ({fine_xy[0] * 1000:.1f},{fine_xy[1] * 1000:.1f})mm",
        )

    def _log_unavailable(self, label: str, plane_reason: str) -> None:
        """开关开但双拍前提缺失：单拍继续并留痕（能力边界声明，非失败兜底）。

        模型缺失优先于平面缺失作原因（两者同缺时模型是更根本的缺口）。
        """
        if self._log_cb is None:
            return
        detail = plane_reason if self._model_ready() else _MODEL_MISSING
        self._log_cb("task_optical_centering", f"{label}: 双拍前提缺失（{detail}），本次单拍")

    def _log_fine_miss(self, label: str) -> None:
        """精拍丢目标留痕（2026-09-27 语义改版）：不再上抛炸步，交恢复链处理。"""
        self._log_cb_call(f"{label}: 精拍丢目标（粗拍命中后归中移位失检），交由既有失败/恢复路径换点位重试")

    def _log_cb_call(self, message: str) -> None:
        if self._log_cb is not None:
            self._log_cb("task_optical_centering", message)


def _selected_candidate(result):
    """选择结果中 selected=True 的候选（无则 None）。"""
    return next((candidate for candidate in result.candidates if candidate.selected), None)


def _surface_area(surface: ObservationSurface) -> Literal["source", "target"]:
    """观察表面 → 归中微移区域（源区/目标区，motion flow 的 area 语义）。"""
    return "source" if surface is ObservationSurface.SOURCE_BLOCK else "target"


def _xy_of(selected_or_obj) -> tuple[float, float] | None:
    """候选/对象的基坐标 xy；None 安全（日志与坐标提取共用）。"""
    if selected_or_obj is None:
        return None
    obj = getattr(selected_or_obj, "obj", selected_or_obj)
    return (obj.x, obj.y)


__all__ = [
    "CenteredMeasurement",
    "CenteringResult",
    "OpticalCentering",
    "OpticalCenteringError",
    "centered_capture_pose",
]
