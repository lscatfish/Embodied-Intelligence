# SPDX-License-Identifier: Apache-2.0
"""全局相机模型标定会话服务（issue #590；#649 收口为纯模型会话，槽底/台面拆到 plane/session）。

序列引擎形态（issue #672 期 3 PR-A）：流程 = 显式动作序列 ``HOMOGRAPHY_SEQUENCE``
（序列即数据），步骤对象实现统一四方法契约（``sequence.CalibrationStep`` 的
prepare / confirm / skip / view，无 run）；anchor 锚定前置到 start 旁路
（issue #734，ADR 0024——点开始即 GETPOSE 记录标定块世界坐标 F，不移动机器人；
记录与 z 校验走 ``calibration/anchor.py`` 公共原语，issue #735）：

1. locate（必需，issue #734）：归中定位——抬臂回观察位，无模型走 3 点粗定位
   （观察位 + X/Y 各偏一步解像素雅可比）取代机械偏移盲猜，有模型直接一步归中；
   就位后拍照复检（色块中心距光心超图宽 2% 按当前帧再修正，最多 2 轮，不收敛
   显式报错）；步长未手填时按像素-per-mm + 照片分辨率自动反算铺满视野；收尾记
   sweep_base_pose + 可达性硬闸（#632 自 anchor 步迁入本步——步长敲定后才可判）；
2. sweep（必需，多点步）：多档高度（标准 / +5cm / +10cm，可配）各扫一遍网格——
   confirm 逐点推进（载荷 ``{"index": n}`` 可指定重扫），抬高档步长按档首实测
   比例放大（issue #773：光心工作高度不定，不信法兰距离比；自动步长会话抬高档
   角点实拍验证不出画），检测目标 = 标定块彩色顶面，点对合成沿用平移恒等式
   world = F + (P_base − P_i)；finish 标定求解的 reference_pose 与档位法兰 Z
   同样以 sweep_base_pose 为基准（issue #784——若以示教观察点 obs 求解，
   归中后 base ≠ obs 会使模型世界系整体平移 (base − obs)，抓放带恒定系统偏差）；
3. review（必需）：复核——confirm 载荷带 ``{"index"}`` 为单点重扫、缺省即 finish
   求解模型（含畸变自标定，结构化 DLT + Nelder-Mead）→ 质量闸 → 有效焦距自动估计
   闸（issue #1811：估计通过才发布，模型换算到估计焦距并随档诊断；估计不稳定/
   不可辨识保留现有模型不发布）→ 直接发布相机模型（平面存档缺省，模块 2
   plane/session 另行标定）。

步骤间传递中间结果的唯一通道是会话状态对象（``CameraCalibrationSession``）上的
显式字段（规范 §2.2 硬条款）；序列游标由 ``SequenceRunner`` 随会话持有（引擎不
发明持久化——重启丢会话，维持 #590 既有语义）。旁路操作（start / cancel /
exclude）不进序列，留在 ``HomographySweepService``（#672 裁决 4）。
杯尖偏心双触（原序列第一步 tip，issue #658）已按领域归属拆出为独立工具标定
会话（``calibration/tool/``，issue #735）——相机标定序列不再含工具标定步骤，
会话内 jog 亦随 tip 步一并退役（#668 的 jog 语义由 tool 会话继承）。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from embodied_agent.calibration.anchor import AnchorRejectedError, record_anchor
from embodied_agent.calibration.homography.errors import HomographySessionError, require_robot
from embodied_agent.calibration.homography.grid_shapes import DEFAULT_SHAPE, GridShape, resolve_shape
from embodied_agent.calibration.homography.locate import Locator
from embodied_agent.calibration.homography.reachability import (
    parse_tier_raises,
    tier_step_m,
)
from embodied_agent.calibration.homography.scanner import SweepPointScanner
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.camera.model import (
    MIN_POINTS_PER_TIER,
    GlobalCameraModel,
    IntrinsicsQualityPolicy,
    SweepTier,
    estimate_calibrated_intrinsics,
    renormalize_focal,
)
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.vision.opencv.detection_service import DetectionService
from robot_protocol.pose import RobotPose

# 每档最少确认点数：工程鲁棒性阈值，唯一声明在 camera/model.MIN_POINTS_PER_TIER
# （与 calibrate 入口校验共用单点；issue #1042 起 start 会话闸同源引用）
# finish 质量闸阈值（px）：在参考宽度下标定，按实际图宽等比换算（issue #644——
# #641 分辨率 1280→3072 后同一物理误差像素数 ×2.4，旧绝对阈值误拦合格数据）。
# #639 复审裁决：阈值大幅放宽到名义保留——跨档一致性指标对量化噪声敏感
# （实测上限 7px），1.0px 定标于 1280 时代、无物理依据，闸只拦灾难性数据；
# 保留闸结构而非删除，方便日后定标回收（10.0px@1280 ≈ 3072 下 24px）。
QUALITY_GATE_PX = 10.0
GATE_REFERENCE_WIDTH_PX = 1280

# 畸变可辨识性闸余量（issue #670 期 1，改善量判据）：解畸变相对零畸变的重投影改善
# 须超过重投影噪声才可信——否则畸变解把噪声当信号拟合（不可辨识）。依据 2026-08-21
# 现场 27 点重放：零畸变 0.7315px → 解畸变 0.6384px，改善仅 0.09px < 噪声 0.64px
# 属噪声拟合，外推致远槽 1~3mm 径向系统偏差。旧「效应 ~0.5px」口径（仅估径向项、
# 漏切向 p1/p2）已废弃。
DISTORTION_IDENTIFIABILITY_MARGIN = 1.0

# 扫点覆盖度警告比例（issue #670 期 2）：入账户对像素到主点最大半径低于
# 该比例 × 图宽 → 远场单应/畸变外推无约束，警告引导铺满视野（只警告不阻断，
# 与期 1 可辨识性闸互补——闸保不犯错，警告引导铺满）。3072 图宽下 ≈1382px，
# 依据期 2 现场目标：覆盖半径 ≥1200px。
COVERAGE_WARN_RATIO = 0.45


@dataclass
class SweepRecord:
    """逐点记录。status: pending=待扫 / confirmed=检测确认 / skipped=失败或剔除。"""

    status: str = "pending"
    pixel_xy: list[float] | None = None
    world_xy: list[float] | None = None
    image_filename: str | None = None
    detection: dict | None = None
    fail_reason: str | None = None
    excluded: bool = False  # 人工剔除标记（与检测失败区分，前端重扫判定用）

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "pixel_xy": self.pixel_xy,
            "world_xy": self.world_xy,
            "image_filename": self.image_filename,
            "detection": self.detection,
            "fail_reason": self.fail_reason,
            "excluded": self.excluded,
        }

    def confirm(self, det: dict, world_xy: list[float], color: str) -> None:
        """检测命中：记录像素/世界点对与检测证据（重扫时复位人工剔除标记）。"""
        self.status = "confirmed"
        self.pixel_xy = [det["center_u"], det["center_v"]]
        self.world_xy = world_xy
        self.detection = {
            "center_u": det["center_u"],
            "center_v": det["center_v"],
            "angle_deg": det["angle_deg"],
            "area": det["area"],
            "corners_px": det["corners_px"],
            "color": color,
        }
        self.fail_reason = None
        self.excluded = False

    def mark_skipped(self, fail_reason: str) -> None:
        """检测失败：清空点对与证据（重扫时复位人工剔除标记）。"""
        self.status = "skipped"
        self.pixel_xy = None
        self.world_xy = None
        self.detection = None
        self.fail_reason = fail_reason
        self.excluded = False

    def mark_excluded(self) -> None:
        """人工剔除（review 阶段）：置 skipped + excluded 标记（与检测失败区分）。"""
        self.status = "skipped"
        self.fail_reason = "人工剔除（误识别）"
        self.excluded = True


@dataclass
class CameraCalibrationSession:
    """一次多高度标定会话的全量状态（序列步骤间显式传递的唯一通道，规范 §2.2）。

    步骤推进状态由 SequenceRunner 游标派生（view 的 ``phase`` 由服务注入，
    取值 = 当前步骤 id：locate / sweep / review，序列完成为 done）。
    anchor 由 start 旁路前置记录（issue #734）：点开始即 GETPOSE 落 F。
    """

    waypoint: str
    color: str
    grid_step_mm: float | None  # X 基础步长（mm）；None = 自动（locate 反算铺满视野后写回，issue #734）
    raises_m: tuple[float, ...]
    shape: GridShape
    anchor: dict  # start 前置记录的法兰位姿 F {"x","y","z"}（米，issue #734——构造必填，消费方不再判空）
    grid_step_y_mm: float | None = None  # Y 步长（mm，issue #670 期 2 可变长宽比）；None = 自动/与 X 同
    sweep_base_pose: RobotPose | None = None  # 归中观察位（issue #734 locate 步收尾写入）
    tier_index: int = 0  # 当前档序号
    point_index: int = 0  # 档内游标：下一个待扫点序号
    records: list[list[SweepRecord]] = field(default_factory=list)
    model: GlobalCameraModel | None = None
    # locate 步子状态（issue #734）：子阶段游标 / 粗定位样本 / 雅可比 / 复检轮数
    locate_stage: str = "obs"
    locate_samples: list[dict] = field(default_factory=list)
    locate_jacobian: tuple[tuple[float, float], tuple[float, float]] | None = None
    locate_rounds: int = 0
    # 步长来源标记（locate 收尾写入）：True = 自动反算（扫点前逐档实拍验证角点不出画）；
    # False = 人工手填（抬高档只按实测比例缩放，不重算铺满、不验证）
    steps_auto: bool = False
    # 基准高度实测像素尺度（px/m，首次抬高档探针时在 sweep_base 处补测，一会话一次）：
    # 档间比例证据的基准——粗定位雅可比量于观察位而非归中位，透视下两者可差 10%+，
    # 不可借用作比例基准（issue #773）
    measured_base_px_per_m: float | None = None
    # 各档步长裁决缓存（米，键 = 档序号）：档 0 = 基准步长（locate 反算/手填原值），
    # 抬高档 = 档首实测后重算/缩放（自动会话再经角点实拍验证）；scan 消费；
    # 固定倍率覆盖（US23）时不走实测
    measured_tier_steps: dict[int, tuple[float, float]] = field(default_factory=dict)
    # 抬高档实测像素尺度比例（当档实测 X 列幅值 ÷ 基准高度实测尺度）：档首探针写入，
    # view 暴露（每档独立实测的直接证据，issue #773）
    measured_tier_ratios: dict[int, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.records:
            self.records = [[SweepRecord() for _ in range(self.shape.total_points)] for _ in self.raises_m]

    @property
    def total_points(self) -> int:
        """全部档总点数。"""
        return self.shape.total_points * len(self.raises_m)

    def tier_flange_z(self, obs_z: float) -> float:
        return obs_z + self.raises_m[self.tier_index]

    def tier_step_m(self, obs_z: float, *, scale: float = 0.0) -> float:
        """当前档 X 步长（米，旧单步长口径保留——预检/日志等单值消费方）。"""
        return self.tier_step_xy(obs_z, scale=scale)[0]

    @property
    def base_step_xy_mm(self) -> tuple[float, float]:
        """基准档 (X, Y) 步长（mm；Y 缺省与 X 同值）。仅在 locate 收尾后可达。"""
        return (self.grid_step_mm, self.grid_step_mm if self.grid_step_y_mm is None else self.grid_step_y_mm)

    def tier_step_xy(self, obs_z: float, *, scale: float = 0.0) -> tuple[float, float]:
        """当前档 (X, Y) 双步长（米，issue #670 期 2 可变长宽比）。

        Y 步长 = X 步长公式独立套用 grid_step_y_mm（None 时与 X 同值）；
        公式单点实现于 homography/reachability.tier_step_m（与可达性判定共用，issue #632）。

        scale=0（默认配置）按几何距离比自动放大（抬高档距锚点更远、相似三角形）——
        法兰距离比仅余两个消费方：可达性预估（高估=安全方向）与固定倍率覆盖外的
        旧口径；sweep 实际扫点步长由档首实测裁决（issue #773，不信法兰距离比）。
        scale>0 为固定倍率覆盖（US23 物理常数进配置）。

        仅在 locate 步完成后可达（步长已敲定、anchor 已由 start 前置记录，issue #734）。
        """
        anchor_z = self.anchor["z"]
        base_x_mm, base_y_mm = self.base_step_xy_mm
        return (
            tier_step_m(
                base_x_mm,
                obs_z,
                anchor_z,
                self.raises_m,
                self.tier_index,
                scale=scale,
            ),
            tier_step_m(
                base_y_mm,
                obs_z,
                anchor_z,
                self.raises_m,
                self.tier_index,
                scale=scale,
            ),
        )

    def view(self) -> dict:
        """会话全量状态（前端切页恢复用；phase 由服务按序列游标注入）。"""
        return {
            "active": True,
            "waypoint": self.waypoint,
            "color": self.color,
            "grid_step_mm": self.grid_step_mm,
            "grid_step_y_mm": self.grid_step_y_mm,
            "raises_m": list(self.raises_m),
            "shape": self.shape.name,
            "anchor": self.anchor,
            "sweep_base_pose": None if self.sweep_base_pose is None else self.sweep_base_pose.to_dict(),
            "tier_index": self.tier_index,
            "point_index": self.point_index,
            "points_per_tier": self.shape.total_points,
            "total_points": self.total_points,
            "records": [r.to_dict() for tier_records in self.records for r in tier_records],
            "model_solved": self.model is not None,
            "locate_stage": self.locate_stage,
            "locate_rounds": self.locate_rounds,
            "steps_auto": self.steps_auto,
            # 各档实测尺度比例（按档序号对齐，未实测的档为 None；issue #773）
            "measured_tier_ratios": [self.measured_tier_ratios.get(i) for i in range(len(self.raises_m))],
        }


# ─── 序列步骤（issue #672 期 3：流程 = 显式动作序列，删一步只改 HOMOGRAPHY_SEQUENCE）───


@dataclass(frozen=True)
class HomographyStepDeps:
    """homography 序列步骤共享依赖束（会话级：motion/scanner 随会话重建注入）。

    统一构造签名使 ``HOMOGRAPHY_SEQUENCE`` 可被逐类实例化（序列即数据）；
    步骤零会话状态——全部会话状态在 ``CameraCalibrationSession``（ctx）上。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询
    config: AppConfig  # 阈值/档位/焦距等
    store: CameraModelStore  # 全局相机模型存储（组合根唯一实例）
    motion: Any  # HomographyMotion（本会话扫点/就位移动）
    scanner: "SweepPointScanner"  # 单点扫描协作者（sweep 游标推进与 review 重扫共用）
    locator: Any  # locate.Locator（issue #734 归中定位协作者：粗定位/归中复检/步长反算）
    log: Callable[[str, str], None]  # (action, message) 日志回调


class HomographyStep(CalibrationStep):
    """homography 序列步骤基类：统一持依赖束（构造签名一致，序列可按类实例化）。"""

    def __init__(self, deps: HomographyStepDeps):
        self._deps = deps


class LocateCenterStep(HomographyStep):
    """归中定位（必需，issue #734，ADR 0024）：粗定位 + 光心归中复检 + 步长自动反算。

    实质编排在 ``locate.Locator``（与本类经 deps 注入，同 SweepPointScanner 族）；
    confirm 逐子阶段推进（obs → offset_x → offset_y → recheck；有模型 obs 直达
    recheck），复检通过（步长敲定 + 可达性硬闸过）返回 done=True 进扫点。
    期间禁止点动（移位会破坏粗定位样本的位姿-像素对应）。
    """

    id = "locate"
    label = "归中定位"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        result = await self._deps.locator.advance(session)
        result["step"] = self.id
        return result

    def view(self, session: CameraCalibrationSession) -> dict:
        return {
            "jog_allowed": False,
            "skippable": self.skippable,
            "locate_stage": session.locate_stage,
            "locate_rounds": session.locate_rounds,
        }


class SweepStep(HomographyStep):
    """多档扫点（必需，多点步）：confirm 逐点推进，view 暴露计数。

    载荷 ``{"index": n}`` 指定重扫单点（不动游标）；缺省按游标顺序扫，全部档
    扫完（done=True）推进到 review。
    """

    id = "sweep"
    label = "多档扫点"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        index = (payload or {}).get("index")
        result = await self._deps.scanner.scan(session, index)
        result["step"] = self.id
        return result

    def view(self, session: CameraCalibrationSession) -> dict:
        return {
            "jog_allowed": False,
            "skippable": self.skippable,
            "collected": session.tier_index * session.shape.total_points + session.point_index,
            "total": session.total_points,
            "tier_index": session.tier_index,
            "tier_count": len(session.raises_m),
            "points_per_tier": session.shape.total_points,
        }


class ReviewFinishStep(HomographyStep):
    """复核与发布（必需）：confirm 载荷带 index 为单点重扫、缺省即 finish 求解发布。

    质量门：重投影/跨档一致性超阈值 → 阻断不入库（US7 自检）；confirmed 占比低 →
    warning（可救场复核）。发布后会话即清（终态，由服务 teardown），槽底/台面由
    独立平面标定模块（plane/session）另行标定。人工剔除走旁路 exclude 端点。
    """

    id = "review"
    label = "复核发布"
    skippable = False

    async def confirm(self, session: CameraCalibrationSession, payload: dict | None = None) -> dict:
        index = (payload or {}).get("index")
        if index is not None:
            result = await self._deps.scanner.scan(session, int(index))
            result["step"] = self.id
            result["done"] = False  # 重扫不推进（复核仍待 finish 确认）
            return result
        return await self._finish(session)

    def view(self, session: CameraCalibrationSession) -> dict:
        records = [r for tier in session.records for r in tier]
        failed = sum(1 for r in records if r.status == "skipped" and not r.excluded)
        return {
            "jog_allowed": False,
            "skippable": self.skippable,
            "total": session.total_points,
            "confirmed_count": sum(1 for r in records if r.status == "confirmed"),
            "failed_count": failed,
            "has_failures": failed > 0,
        }

    async def _finish(self, session: CameraCalibrationSession) -> dict:
        deps = self._deps
        tiers = self._collect_tiers(session)
        warnings: list[str] = []
        min_ratio = deps.config.sweep_min_confirmed_ratio
        total_points = session.total_points
        confirmed_count = sum(len(tier.point_pairs) for tier in tiers)
        if confirmed_count < total_points * min_ratio:
            warnings.append(
                f"confirmed 点 {confirmed_count}/{total_points} 低于 {min_ratio:.0%}，"
                "覆盖率偏低，建议复核采集点（失败/剔除过多会拉低标定可信度）"
            )
        # 模型参考位姿必须对齐点对恒等式基准（归中扫点位，issue #784）：
        # 归中后 base ≠ 示教观察点，若用 obs 求解，模型世界系被整体平移 (base − obs)，
        # 抓放坐标带恒定系统偏差。序列守卫保证此处 sweep_base_pose 必设。
        reference_pose = replace(session.sweep_base_pose)
        image_size = await self._probe_image_size(session)
        # 归一化初值（issue #1811）：强类型配置字段必有值，直读不兜底；只影响本轮
        # 求解的去畸变归一化域，估计通过后模型发布估计焦距
        focal = float(deps.config.camera_focal_px)
        # 标定求解是否解畸变（issue #670 期 1）：finish 活读 config（与 focal 同款）
        solve_distortion = bool(getattr(deps.config, "camera_distortion_solve", True))
        try:
            model = await asyncio.to_thread(
                GlobalCameraModel.calibrate,
                list(tiers),
                reference_pose=reference_pose,
                anchor_touch_z=session.anchor["z"],
                focal_px=focal,
                image_size=image_size,
                solve_distortion=solve_distortion,
            )
        except Exception as exc:
            raise HomographySessionError(f"标定求解失败（点对可能退化/重复）: {exc}") from exc
        # 畸变可辨识性闸（issue #670 期 1，改善量判据）：解畸变相对零畸变的重投影
        # 改善须超过噪声才可信——现场 0.73→0.64 仅改善 0.09px < 噪声 0.64px 属噪声拟合
        # （覆盖内畸变效应不真实，外推致远槽引入 1~3mm 径向系统偏差）。离线双解成本
        # 可忽略；不可辨识 → 发布零畸变模型 model_z，distortion_gated=True 区分
        # 「被动收缩」与「主动关闭」（camera_distortion_solve=False）。
        distortion_gated = False
        if solve_distortion:
            model_d = model
            model_z = await asyncio.to_thread(
                GlobalCameraModel.calibrate,
                list(tiers),
                reference_pose=reference_pose,
                anchor_touch_z=session.anchor["z"],
                focal_px=focal,
                image_size=image_size,
                solve_distortion=False,
            )
            improvement_px = model_z.quality.reprojection_error_px - model_d.quality.reprojection_error_px
            noise_px = model_d.quality.reprojection_error_px
            if improvement_px <= noise_px * DISTORTION_IDENTIFIABILITY_MARGIN:
                model = model_z
                distortion_gated = True
                message = (
                    f"畸变拟合改善 {improvement_px:.2f}px ≤ 重投影噪声 {noise_px:.2f}px"
                    f"（零畸变 {model_z.quality.reprojection_error_px:.2f}px → 解畸变 "
                    f"{model_d.quality.reprojection_error_px:.2f}px），不可辨识"
                    "——已收缩为零畸变（铺满视野的大覆盖扫点可获得真实约束，issue #670）"
                )
                warnings.append(message)
                deps.log("camera_model_distortion_gated", message)
        else:
            warnings.append("畸变求解已配置关闭，直接发布零畸变模型")
        # 数据自检闸（US7「不带病入库」）：重投影/跨档一致性超阈值 → 阻断发布，
        # 当场发现方块被碰/朝向漂移；confirmed 占比低仍走 warning（可救场复核）。
        # 阈值按图宽换算（issue #644），基准值 #639 复审起大幅放宽为名义保留
        # （只拦灾难性数据），依据见 QUALITY_GATE_PX 常量注释。
        # 对「最终发布模型」执行（可辨识性闸收缩后以零畸变模型指标过闸）。
        gate_px = QUALITY_GATE_PX * image_size[0] / GATE_REFERENCE_WIDTH_PX
        if model.quality.reprojection_error_px > gate_px:
            hint = ""
            if not solve_distortion:
                hint = "（畸变求解已配置关闭，若数据含明显畸变请开启 camera_distortion_solve 后重试）"
            raise HomographySessionError(
                f"结构模型重投影误差 {model.quality.reprojection_error_px:.2f}px 超阈值（{gate_px:.1f}px），"
                "扫点数据带病不入库——请复核误识别点/重扫" + hint
            )
        if model.quality.tier_consistency_px > gate_px:
            raise HomographySessionError(
                f"跨档一致性 {model.quality.tier_consistency_px:.2f}px 超阈值（{gate_px:.1f}px）"
                "（第三列不共线/前两列不重合），疑似扫点期间方块被碰或朝向漂移，不带病入库——请重扫"
            )
        # 有效焦距自动估计（issue #1811）：消费已过质量闸的最终候选模型，3 组确定性
        # 分层留出验证估计质量。只有 estimated 才发布——估计不稳定/不可辨识时保留
        # 现有已发布模型（无旧模型则保持未标定），不把归一化初值伪装成测量值；
        # 会话保留在 review，可复核/重扫后重试。子集拟合的畸变状态取最终候选实际
        # 状态（已被可辨识性闸收缩为零畸变的模型不得在子集重新解畸变）。
        try:
            intrinsics = await asyncio.to_thread(
                estimate_calibrated_intrinsics,
                model,
                list(tiers),
                image_size=image_size,
                solve_distortion=solve_distortion and not distortion_gated,
                policy=IntrinsicsQualityPolicy(heldout_gate_px=gate_px),
            )
        except Exception as exc:
            # 与上方 calibrate 同款包装：数据退化已在协调入口内转为诊断状态，这里
            # 兜住的是编程/环境异常（如 cv2 缺失），统一会话错误口径不裸抛 500
            raise HomographySessionError(f"有效焦距估计异常: {exc}") from exc
        if intrinsics.status != "estimated":
            raise HomographySessionError(
                f"有效焦距估计未通过（status={intrinsics.status}），模型未发布、已保留现有模型，"
                f"可复核扫点后重试: {intrinsics.failure_reason}"
            )
        # 估计通过：模型换算到估计焦距（等价重参数化，几何逐点不变；issue #1811）
        model = renormalize_focal(model, float(intrinsics.estimated_focal_px))
        # 覆盖度自检（issue #670 期 2，与期 1 闸互补——闸保不犯错，警告引导铺满）：
        # 入账户对像素到主点的最大半径低于 COVERAGE_WARN_RATIO × 图宽 → 远场
        # 单应/畸变外推无约束。只警告不阻断（数据本身可能仍合格）。
        coverage_px = max(
            math.hypot(u - model.principal_u, v - model.principal_v) for tier in tiers for (u, v), _ in tier.point_pairs
        )
        if coverage_px < COVERAGE_WARN_RATIO * image_size[0]:
            coverage_warning = (
                f"扫点覆盖半径仅 {coverage_px:.0f}px（图宽 {image_size[0]}），远场单应/畸变外推无约束"
                "——请加大网格行列或步长铺满视野（issue #670 期 2）"
            )
            warnings.append(coverage_warning)
            deps.log("camera_model_coverage_warn", coverage_warning)
        stored = await asyncio.to_thread(deps.store.publish, model, plane_archives=None, intrinsics_estimate=intrinsics)
        deps.log(
            "camera_model_finish",
            f"模型求解完成并发布: {confirmed_count} 点，重投影 {model.quality.reprojection_error_px:.3f}px，"
            f"有效焦距估计 {model.focal_px:.1f}px（留出离散度 {intrinsics.subset_focal_spread:.2%}，"
            f"留出误差 {intrinsics.heldout_rms_px:.3f}px），"
            f"畸变 {np.round(model.distortion, 5).tolist()}（平面存档缺省，待平面标定模块写入）",
        )
        for warning in warnings:
            deps.log("camera_model_finish_warn", warning)
        return {
            "ok": True,
            "done": True,
            "step": self.id,
            "published": True,
            "fingerprint": stored.fingerprint,
            "reprojection_error_px": round(model.quality.reprojection_error_px, 3),
            "tier_consistency_px": round(model.quality.tier_consistency_px, 3),
            "distortion": [round(value, 6) for value in model.distortion],
            "point_count": confirmed_count,
            "warnings": warnings,
            "distortion_gated": distortion_gated,
            "intrinsics_estimate": intrinsics.to_dict(),
        }

    def _collect_tiers(self, session: CameraCalibrationSession) -> list[SweepTier]:
        tiers: list[SweepTier] = []
        # 档位法兰 Z 与扫点实际高度同一基准（issue #784）：扫点 tier_z = base.z + raises
        base_z = session.sweep_base_pose.z
        for tier_index, records in enumerate(session.records):
            pairs = [
                (tuple(record.pixel_xy), tuple(record.world_xy)) for record in records if record.status == "confirmed"
            ]
            if len(pairs) < MIN_POINTS_PER_TIER:
                raise HomographySessionError(f"第 {tier_index + 1} 档确认点不足（{len(pairs)}/{MIN_POINTS_PER_TIER}）")
            tiers.append(SweepTier(flange_z=base_z + session.raises_m[tier_index], point_pairs=tuple(pairs)))
        return tiers

    async def _probe_image_size(self, session: CameraCalibrationSession) -> tuple[int, int]:
        """从扫点证据图读取相机分辨率（图像是事实来源，不依赖配置抄写）。"""
        for records in session.records:
            for record in records:
                if record.status == "confirmed" and record.image_filename:
                    image_dir = Path(getattr(self._deps.config, "image_dir", "./data/images"))
                    image = await asyncio.to_thread(cv2.imread, str(image_dir / record.image_filename))
                    if image is not None:
                        height, width = image.shape[:2]
                        return (int(width), int(height))
        raise HomographySessionError("无法读取扫点证据图确定相机分辨率")


# 序列即数据（issue #672 期 3）：homography 流程的唯一声明——删/换一步只改本元组，
# 其余步骤零改动。issue #734：anchor 前置为 start 旁路动作（不占序列步），新增
# locate 归中定位步；issue #735：杯尖双触（tip）按领域归属拆出到 calibration/tool/
# 独立工具标定会话，相机标定序列回归纯相机域三步。
HOMOGRAPHY_SEQUENCE: tuple[type[HomographyStep], ...] = (
    LocateCenterStep,
    SweepStep,
    ReviewFinishStep,
)


class HomographySweepService:
    """多高度标定会话服务（序列引擎形态，issue #672 期 3）：持会话状态与序列游标。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``HOMOGRAPHY_SEQUENCE`` 实例化步骤；序列推进经 ``prepare_step`` / ``confirm_step``
    / ``skip_step``（旧 anchor/tip_*/sweep/finish 相位端点已删，#672 裁决 2 无兼容期）。
    旁路操作（start/cancel/status/exclude）不进序列，留在本服务（裁决 4）。
    ``phase`` 字段语义由游标派生（= 当前步骤 id，序列完成为 done），保持返回 dict
    中前端所需字段语义连续。

    依赖经构造注入：robot（None 时 anchor/sweep 报 503）、waypoints（点位示教查询 +
    观察位取值）、get_context（取 vision 的拍照能力）、detection（色块检测）、
    config（vision_backend 决定检测策略/焦距/档位）、logger（None 则静默）、
    camera_model_store（必填——issue #401 实例归一：生产始终注入组合根唯一实例，
    发布后的热更新经 store 订阅机制驱动）。
    """

    def __init__(
        self,
        *,
        robot=None,
        waypoints=None,
        get_context: Callable | None = None,
        detection: DetectionService | None = None,
        config: AppConfig | None = None,
        motion=None,
        logger=None,
        camera_model_store: CameraModelStore,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._get_context = get_context
        self._detection = detection
        self._config = config
        self._motion_manager = motion
        self._motion = None  # HomographyMotion：扫点移动
        self._logger = logger
        self._store = camera_model_store
        self._session: CameraCalibrationSession | None = None
        self._runner: SequenceRunner | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> CameraCalibrationSession:
        if self._session is None:
            raise HomographySessionError("未开始标定会话")
        return self._session

    def _tier_raises(self) -> tuple[float, ...]:
        raw = getattr(self._config, "camera_tier_raises_m", "0.0,0.05,0.10") if self._config else "0.0,0.05,0.10"
        try:
            return parse_tier_raises(raw)
        except ValueError as exc:
            raise HomographySessionError(str(exc)) from exc

    def _current_step_id(self) -> str | None:
        """当前步骤 id（会话存活期间 runner 与会话同建同清）。"""
        if self._runner is None:
            return None
        return self._runner.current_id

    def _build_sequence(self) -> tuple[HomographyStep, ...]:
        """按 HOMOGRAPHY_SEQUENCE 实例化本会话步骤（会话级依赖 motion 随会话注入）。"""
        deps = HomographyStepDeps(
            robot=self._robot,
            waypoints=self._waypoints,
            config=self._config,
            store=self._store,
            motion=self._motion,
            scanner=SweepPointScanner(
                robot=self._robot,
                motion=self._motion,
                detection=self._detection,
                config=self._config,
                get_context=self._get_context,
                log=self._log,
            ),
            locator=Locator(
                robot=self._robot,
                waypoints=self._waypoints,
                motion=self._motion,
                detection=self._detection,
                config=self._config,
                store=self._store,
                get_context=self._get_context,
                log=self._log,
                session_error=HomographySessionError,
            ),
            log=self._log,
        )
        return tuple(step_cls(deps) for step_cls in HOMOGRAPHY_SEQUENCE)

    def _aggregate_view(self, session: CameraCalibrationSession, result: dict | None = None) -> dict:
        """聚合游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。

        result 为 None 时基于 ``session.view()`` 新建；否则原地补齐并返回。
        """
        if result is None:
            result = session.view()
        result["phase"] = self._current_step_id() or "done"
        aggregate = self._runner.view(session)
        result["sequence"] = aggregate["sequence"]
        result["current"] = aggregate["current"]
        result["view"] = aggregate["view"]
        return result

    def _decorate(self, result: dict) -> dict:
        """补游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。"""
        return self._aggregate_view(self._session, result)

    def _teardown(self) -> None:
        """清会话（含序列游标）与运动引用——序列完成（finish 发布）/ cancel 共用。"""
        self._session = None
        self._runner = None
        self._motion = None

    # ─── 会话 ───

    def session_view(self) -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。

        含序列聚合（sequence/current/view，#672 期 3）与游标派生 phase。
        """
        if self._session is None:
            return {"active": False}
        return self._aggregate_view(self._session)

    async def start(
        self,
        *,
        waypoint: str,
        color: str,
        grid_step_mm: float | None,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        grid_step_y_mm: float | None = None,
    ) -> dict:
        """串行创建会话，避免与在途取消或扫点交错。"""
        async with self._operation_lock:
            return await self._start(
                waypoint=waypoint,
                color=color,
                grid_step_mm=grid_step_mm,
                force=force,
                shape_name=shape_name,
                grid_step_y_mm=grid_step_y_mm,
            )

    async def _start(
        self,
        *,
        waypoint: str,
        color: str,
        grid_step_mm: float | None,
        force: bool = False,
        shape_name: str = DEFAULT_SHAPE,
        grid_step_y_mm: float | None = None,
    ) -> dict:
        """开始标定会话并前置记录 anchor（issue #734，ADR 0024），不移动机器人。

        用户已用示教器把吸盘贴到标定块顶面中心：点开始即 GETPOSE 记录当前法兰位
        为 anchor F（xy = 块世界坐标、z = 块顶接触高度，全场扫点点对的世界基准）。
        issue #190 校验链前置到本步：当前 z 比观察位 z 至少低 anchor_min_drop_m
        （默认 50mm），否则拒绝开始。归中/可达性硬闸由 locate 步承接（步长敲定后
        才可判）。grid_step_mm=None = 步长自动（locate 反算铺满视野后写回）。
        已有进行中会话时抛 409（前端弹确认后以 force=true 重试）。
        grid_step_y_mm（issue #670 期 2 可变长宽比）：Y 向基础步长，None = 与 X 同。
        """
        if self._session is not None and not force:
            raise HomographySessionError(
                {"message": "已有进行中的标定会话", "session": self.session_view()}, status_code=409
            )
        obs = self._waypoints.get(waypoint)
        if obs is None:
            raise HomographySessionError(f"点位 {waypoint} 未示教，请先在点位与校核页示教")
        try:
            shape = resolve_shape(shape_name)
        except LookupError as exc:
            raise HomographySessionError(str(exc)) from exc
        # 每档点数闸（issue #1042）：全局相机模型标定每档需 ≥MIN_POINTS_PER_TIER 点
        # （工程鲁棒性阈值——4 点/档即唯一可解，但 4/5 点对噪声敏感，6 点是噪声均化 +
        # 畸变可辨识 + 一致性冗余所需的保守点数，非求解数学下限），低点数形状
        # （cross5=5 / grid2x2=4）records 上限封死、整场扫完也无法可靠 finish
        # （会话不可挽救，只能 cancel 重开）——闸前移到 start 在 0 成本报错引导换形状。
        # 每档 ≥6 是「本求解流程的属性」而非「形状的属性」：形状注册表与 plane 网格
        # 扫点流程共用（只扫点不解算），低点数形状在 plane 流程仍合法，故不删形状、
        # 不把阈值写进注册表。
        if shape.total_points < MIN_POINTS_PER_TIER:
            raise HomographySessionError(
                f"形状 {shape.name} 每档 {shape.total_points} 点，低于全局相机模型标定的"
                f"工程鲁棒性阈值（每档 {MIN_POINTS_PER_TIER} 点），扫完也难以保证可靠的"
                f"求解质量——请改选每档不少于 {MIN_POINTS_PER_TIER} 点的网格"
                f"（如 2×3 / 3×2 起步、九点、十六点）"
            )
        # 对角点闸（issue #1295）：全局相机模型标定的角点实拍验证（scanner.
        # _fit_steps_to_frame）依赖对角点取各轴最坏位移；无对角点形状若通过点数闸
        # 静默进入验证会零次执行直接放行——兜底网漏洞。与点数闸同语义：「本求解
        # 流程的属性」而非「形状的属性」，不写进注册表。正常顺序下 cross5 先被
        # 点数闸拦截，本闸只为未来「≥6 点无对角点」形状服务。
        if not shape.has_diagonal_corners():
            raise HomographySessionError(
                f"形状 {shape.name} 无对角点，全局相机模型标定的角点实拍验证依赖对角点"
                "取各轴最坏位移——请改选矩形网格形状（如九点、十六点）；"
                "确需无对角点形状请先扩展角点选取契约（issue #1295）"
            )
        raises = self._tier_raises()
        robot = require_robot(self._robot)
        try:
            anchor = await record_anchor(robot, obs, min_drop_m=self._config.anchor_min_drop_m)
        except AnchorRejectedError as exc:
            self._log("camera_model_anchor_rejected", f"anchor 拒绝: {exc}")
            raise HomographySessionError(str(exc)) from exc
        self._session = CameraCalibrationSession(
            waypoint=waypoint,
            color=color,
            grid_step_mm=grid_step_mm,
            raises_m=raises,
            shape=shape,
            grid_step_y_mm=grid_step_y_mm,
            anchor=anchor,
        )
        if self._motion_manager is None:
            self._session = None
            raise HomographySessionError("运动管理器未注入", status_code=503)
        try:
            self._motion = await self._motion_manager.start_homography()
        except Exception as exc:
            # 运动建立失败须对称清理（issue #758）：会话已置上，不清则悬挂——
            # 后续 start 恒 409、hub liveness 恒判活跃，只能 force 强开解锁
            self._teardown()
            raise HomographySessionError(f"运动会话建立失败：{exc}", status_code=503) from exc
        self._runner = SequenceRunner(self._build_sequence())
        self._log(
            "camera_model_start",
            f"多高度标定开始: {waypoint}（{color}，{len(raises)} 档 × {shape.total_points} 点，"
            f"步长 {'自动' if grid_step_mm is None else f'{grid_step_mm:.0f}mm'}）",
        )
        self._log(
            "camera_model_anchor",
            f"anchor 记录（start 前置，issue #734）: 标定块世界=({anchor['x'] * 1000:.1f},{anchor['y'] * 1000:.1f})mm，"
            f"块顶接触高度={anchor['z']:.4f}m（未移动机器人）",
        )
        return {
            "ok": True,
            "phase": self._current_step_id(),
            "waypoint": waypoint,
            "anchor": self._session.anchor,
            "raises_m": list(raises),
            "points_per_tier": shape.total_points,
            "total_points": shape.total_points * len(raises),
        }

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict:
        """当前步骤就位（如 tip 双触的 side 就位）；不推进游标。

        会话守卫在锁内（issue #1053）：与 cancel 的 teardown 同临界区——锁外旧
        会话引用会在并发取消后对 None runner 解引用，AttributeError 逃过业务错误口径。
        """
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.prepare_step(session, step_id, payload)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            return result

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict:
        """确认推进（多点步逐次推进）；序列完成（finish 发布）时清会话。

        会话守卫在锁内（issue #1053），理由同 ``prepare_step``。
        """
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.confirm_step(session, step_id, payload)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    async def skip_step(self, step_id: str) -> dict:
        """跳过当前可选步骤（必需步骤拒绝）；推进游标。

        会话守卫在锁内（issue #1053），理由同 ``prepare_step``。
        """
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.skip_step(session, step_id)
            except SequenceError as exc:
                raise HomographySessionError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    # ─── 旁路操作（#672 裁决 4：不进序列）───

    def exclude(self, index: int) -> dict:
        """复核环节剔除误识别点（旁路，review 步骤可用）：置 skipped + excluded 标记。"""
        session = self._require_session()
        if self._current_step_id() != "review":
            raise HomographySessionError("剔除仅复核（review）阶段可用")
        points_per_tier = session.shape.total_points
        if not 0 <= index < session.total_points:
            raise HomographySessionError(f"点序号越界: {index}")
        tier_index, local_index = divmod(index, points_per_tier)
        record = session.records[tier_index][local_index]
        if record.status != "confirmed":
            raise HomographySessionError(f"点 {index + 1} 非 confirmed，无需剔除")
        record.mark_excluded()
        self._log("camera_model_exclude", f"点 {index + 1}/{session.total_points} 已人工剔除")
        return {"ok": True, "index": index}

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不发布任何模型。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            waypoint = self._session.waypoint
            self._teardown()
            self._log("camera_model_cancel", f"标定已取消: {waypoint}")
            return {"ok": True, "active": False}


__all__ = [
    "CameraCalibrationSession",
    "HOMOGRAPHY_SEQUENCE",
    "HomographySessionError",
    "HomographyStep",
    "HomographyStepDeps",
    "HomographySweepService",
    "LocateCenterStep",
    "ReviewFinishStep",
    "SweepRecord",
    "SweepStep",
]
