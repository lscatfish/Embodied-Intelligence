# SPDX-License-Identifier: Apache-2.0
"""视觉服务对象：检测路由 + 同色消歧 + 观察采图入口。

对上（任务对象）只暴露简单方法，内部委托检测后端（唯一生产实现
OpenCVDetectBackend；VM 颜色检测已随 issue #1333 退役，DetectBackend
Protocol 仅保留为测试注入缝）。适配器输出绝对坐标（米），消歧/占用比较
在机器人基坐标系进行（不同拍照位姿下相机坐标不可比）。
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from math import hypot
from typing import Literal

import cv2

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.camera.store import PlaneArchives
from embodied_agent.logging_utils import logged
from embodied_agent.robot.placement.math import (
    PickTarget,
    free_top_z,
    require_finite,
    slot_top_z,
    stack_top_z,
)
from embodied_agent.vision.backend import DetectBackend
from embodied_agent.vision.capture import FrameSource
from embodied_agent.vision.models import (
    BlockFrameDetections,
    BlockMeasurement,
    BlockObject,
    ColorCandidate,
    ObservationSite,
    ObservationSnapshot,
    TrayObject,
    TraySlotObservation,
    VisionObject,
)
from embodied_agent.vision.opencv.backend import (
    PLANE_SLOT_FLOOR,
    CalibrationNotReadyError,
    OpenCVDetectBackend,
    PlaneNotCalibratedError,
    validate_observation_pose,
)
from embodied_agent.vision.opencv.tray_lines import TrayLineDetector
from embodied_agent.vision.vm.client import VmClient
from embodied_agent.vision.vm.task_image import TaskImagePresentationPort, TaskImageStage
from robot_protocol.colors import to_en, to_zh
from robot_protocol.pose import RobotPose
from robot_protocol.workspace_keys import constellation_key

# 消歧距离阈值（基坐标，米）：已放置方块 20mm 内的同色物体判定为"已放置的方块"
DISAMBIGUATE_THRESHOLD_M = 0.02
# 复检块落槽容差（米，issue #273）：检测噪声数 mm 之上、半槽间距（约 42mm）之下
_CONFIRM_SLOT_TOLERANCE_M = 0.02

# 观察采图颜色口径（#1333 方案 §4）：物块点与托盘点都跑九色（含总决赛新增
# 青/粉/棕）——托盘点复检帧的青/粉/棕候选是纯块色世界观测（归类层按独立方块
# 解释）；六槽色作 BLOCK_PROFILE_COLORS 的基座（托盘六槽基线只含这六色）
SLOT_PROFILE_COLORS: tuple[str, ...] = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")
BLOCK_PROFILE_COLORS: tuple[str, ...] = (*SLOT_PROFILE_COLORS, "CYAN", "PINK", "BROWN")
# 槽线中心与颜色候选中心的匹配容差（像素）：未校准管线参数（#1333 黑框线评估
# 纪律，生产闸值待 #1351 实测），只决定融合归属不影响候选本身
SLOT_LINE_MATCH_TOLERANCE_PX = 30.0


def fuse_tray_slots(
    candidates: list[ColorCandidate],
    line_candidates: list,
    capture_pose: RobotPose,
    model: GlobalCameraModel,
    slot_floor_touch_z: float,
) -> tuple[TraySlotObservation, ...]:
    """颜色候选与槽线候选融合（纯像素域匹配 + 槽底平面解算）。

    模块级公开纯函数（与 select_candidates/assemble_pick_target 同手法）：
    匹配/透传数学全系统仅此一份，测试与 pack4 统计经公开接口复用，不复制
    规则。

    匹配规则：槽线中心与候选中心距离 ≤ SLOT_LINE_MATCH_TOLERANCE_PX 时
    该候选取槽线的 line_quality/angle_deg（source=direct_line），每条槽线
    至多支持一个候选（近者胜）；无槽线支持的候选 source=direct_color、
    line_quality=None。中心世界坐标一律由颜色候选中心解算（颜色携带
    槽的身份）；visible=True（当帧检出即可见，遮挡语义归分类层）。

    线证据透传（issue #1378 语义分层）：匹配上的候选 `evidence_ids` 追加
    ``tray_line:<line_quality:%.2f>:<occlusion_evidence>`` 标签且
    `occlusion_evidence` 取槽线三词表证据（词表单点定义
    ``OCCLUSION_EVIDENCE_VOCABULARY``，见 vision/opencv/tray_lines.py：
    closed/partial_line/line_gap）；未匹配候选 `occlusion_evidence=None`。
    本层只透传、不否决——黑框存在不能单独判定槽空，缺失不能单独判定不是
    槽（block_occluded 归评估层）。
    """
    unused_lines = list(line_candidates)
    slots: list[TraySlotObservation] = []
    for det in candidates:
        matched = None
        if unused_lines:
            distances = [
                hypot(line.center_px[0] - det.center_px[0], line.center_px[1] - det.center_px[1])
                for line in unused_lines
            ]
            best = min(range(len(distances)), key=distances.__getitem__)
            if distances[best] <= SLOT_LINE_MATCH_TOLERANCE_PX:
                matched = unused_lines.pop(best)
        x_mm, y_mm = model.transform(
            det.center_px[0], det.center_px[1], capture_pose=capture_pose, plane_touch_z=slot_floor_touch_z
        )
        slots.append(
            TraySlotObservation(
                slot_id=constellation_key("tray", det.color),
                color=det.color,
                center_xy_m=(x_mm / 1000.0, y_mm / 1000.0),
                frame_angle_deg=det.angle_deg if matched is None else matched.angle_deg,
                source="direct_color" if matched is None else "direct_line",
                visible=True,
                line_quality=None if matched is None else matched.line_quality,
                evidence_ids=(
                    () if matched is None else (f"tray_line:{matched.line_quality:.2f}:{matched.occlusion_evidence}",)
                ),
                occlusion_evidence=None if matched is None else matched.occlusion_evidence,
            )
        )
    return tuple(slots)


def _utc_now_iso() -> str:
    """UTC 时间戳（观测帧证据用，ISO 8601）。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ─── 抓放目标高度组装纯函数（公式唯一实现，issue #637 → #1332 逐实例化 → #1397 收口）───
# 输入已是逐实例测量（BlockMeasurement 携带块高/质量闸），顶面由「当前支撑平面 +
# 块自身高度」解算（free_top_z/slot_top_z/stack_top_z，单点在 robot/placement/math.py），
# 不做任何取数：高度/支撑面缺失或 NaN 直接结构化失败——不存在全局块高、颜色默认
# 高度、旧绝对 Z 存档兜底分支（issue #1332 决议 19 / #1397）。测试替身直接复用
# 本组纯函数注入数据，不复制公式（同一生产数学只锁一层）。


def assemble_pick_target(
    measurement: BlockMeasurement,
    *,
    press_m: float,
    table_touch_z_m: float,
) -> PickTarget:
    """抓取目标组装（方案 §7.2，#1397 收口）：z = 台面接触高度 + 块高 − 下压量。

    顶面由当前支撑平面（台面接触高度，调用方从平面存档取）与当前实例块高
    解算（free_top_z），不再消费测量时的绝对顶面 Z（旧绝对 Z 兜底退休）。
    下压量（press_m）是吸盘弹簧安全余量（config 热更新量，调用方显式传入）。
    XY/角度/姿态基准取多目联合结果与动作绑定帧。
    """
    measurement.require_executable(action="抓取")
    assert measurement.xy_m is not None
    top_z = free_top_z(table_touch_z_m, measurement.height_m) - require_finite(press_m, "下压量")
    return PickTarget(
        x=measurement.xy_m[0],
        y=measurement.xy_m[1],
        z=top_z,
        angle_deg=measurement.angle_deg if measurement.angle_deg is not None else 0.0,
        capture_pose=measurement.capture_pose,
    )


def assemble_place_in_slot_target(tray: TrayObject, carried: BlockMeasurement) -> PickTarget:
    """入槽目标组装（方案 §7.2，#1397 收口）：z = 槽底接触高度 + 被放实例自身高度。"""
    carried.require_executable(action="入槽")
    assert carried.capture_pose is not None
    return PickTarget(
        x=tray.x,
        y=tray.y,
        z=slot_top_z(tray.z, carried.height_m),
        angle_deg=carried.angle_deg if carried.angle_deg is not None else tray.angle,
        capture_pose=carried.capture_pose,
    )


def assemble_place_on_block_target(support: BlockMeasurement, carried: BlockMeasurement) -> PickTarget:
    """叠放目标组装（方案 §7.2，#1397 收口）：z = 承载实例顶面接触高度 + 被放实例自身高度。

    承载块顶面必须当前重新观测（不沿用旧测量）；XY 落在承载块顶面中心。
    """
    support.require_executable(action="叠放承载")
    carried.require_executable(action="叠放")
    assert support.xy_m is not None and carried.capture_pose is not None
    return PickTarget(
        x=support.xy_m[0],
        y=support.xy_m[1],
        z=stack_top_z(support.top_contact_z_m, carried.height_m),
        angle_deg=carried.angle_deg if carried.angle_deg is not None else 0.0,
        capture_pose=carried.capture_pose,
    )


def assemble_recovery_target(
    carry: BlockMeasurement,
    *,
    x_m: float,
    y_m: float,
    angle_deg: float,
    support_top_z_m: float | None,
    table_touch_z_m: float,
    release_clearance_m: float,
) -> PickTarget:
    """恢复目标组装纯函数（#1397/#1399）：z = 释放平面 + 块高 + release_clearance。

    释放平面 = support_top_z_m（承载顶面，已观测）优先，None 时回落
    table_touch_z_m（台面）；两者都缺失/无效（NaN/±inf）明确抛错，不用旧绝对 Z
    兜底。XY/yaw 由调用方传入（原位放回用 PickOrigin.xy_m/angle_deg、安全释放用
    预配置候选 XY）。capacity 质量闸经 carry.require_executable；消费
    stack_top_z/free_top_z 单点（L0 已锁），测试替身直接复用本纯函数注入数据，
    不复制公式（同一生产数学只锁一层）。
    """
    carry.require_executable(action="恢复")
    if carry.height_m is None:
        raise ValueError(f"物块 {carry.color} 物理块高未确定（台面基准缺失），禁止构造恢复目标")
    if support_top_z_m is not None:
        top_z = stack_top_z(support_top_z_m, carry.height_m)
    else:
        top_z = free_top_z(table_touch_z_m, carry.height_m)
    z = top_z + require_finite(release_clearance_m, "释放安全余量")
    return PickTarget(
        x=require_finite(x_m, "恢复目标 x"),
        y=require_finite(y_m, "恢复目标 y"),
        z=z,
        angle_deg=require_finite(angle_deg, "恢复目标角度"),
        capture_pose=carry.capture_pose,
    )


@dataclass
class SelectionCandidate:
    """一次定位中的单个候选及其消歧结论。"""

    index: int
    obj: VisionObject
    pixel: ColorCandidate | None = None
    excluded: bool = False
    selected: bool = False
    reason: str = ""
    distance_to_placed_m: float | None = None
    distance_to_hint_m: float | None = None


@dataclass
class VisionSelectionResult:
    """定位结果：原始候选、排除依据和最终业务选择保持在同一个值对象中。"""

    selected: VisionObject | None
    candidates: list[SelectionCandidate]
    selection_reason: str
    image_path: str | None = None
    plane: str | None = None  # 解算平面语义（None=逐检测估高，slot_floor=槽底存档，#590）
    color_profile: str | None = None
    calibration_pose: RobotPose | None = None
    capture_pose: RobotPose | None = None
    displacement_xy_m: tuple[float, float] = (0.0, 0.0)


def _base_xy(obj: VisionObject) -> tuple[float, float]:
    """物体基坐标 (x_m, y_m)：适配器已输出绝对坐标米。"""
    return (obj.x, obj.y)


def _detection_payload(det: ColorCandidate) -> dict:
    """ColorCandidate → 首页识别框 wire 载荷（task_image.detections 前端契约字段）。"""
    return {
        "center_u": det.center_px[0],
        "center_v": det.center_px[1],
        "angle_deg": det.angle_deg,
        "area": det.area_px,
        "corners_px": [tuple(point) for point in det.corners_px],
    }


def select_candidates(
    objects: list[VisionObject],
    *,
    hint_xy: tuple[float, float] | None = None,
    pixels: list[ColorCandidate] | None = None,
    exclude_near: list[tuple[float, float]] | None = None,
) -> VisionSelectionResult:
    """同色候选消歧纯函数：排除/选择算法全系统仅此一份（issue #1114）。

    入参为纯数据（物体基坐标列表 + 排除集/hint），不碰任何服务状态；生产
    VisionService._select 与测试替身 FakeCompensationVision 共用本函数，
    替身不复制规则（tests/AGENTS.md 纪律 4——同一生产数学只锁一层）。
    排除集完全由调用方传入（任务二已放置位置、补偿会话内已放置落点等，
    issue #310/#311），视觉不持有任何任务状态；同一阈值同一规则。
    """
    candidates = [
        SelectionCandidate(index=index, obj=obj, pixel=pixels[index] if pixels and index < len(pixels) else None)
        for index, obj in enumerate(objects)
    ]
    if not candidates:
        return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")

    exclusion_points = exclude_near or []
    for candidate in candidates:
        base_xy = _base_xy(candidate.obj)
        distances = [hypot(base_xy[0] - x, base_xy[1] - y) for x, y in exclusion_points]
        if distances:
            candidate.distance_to_placed_m = min(distances)
            if candidate.distance_to_placed_m < DISAMBIGUATE_THRESHOLD_M:
                candidate.excluded = True
                candidate.reason = "near_placed_object"

    available = [candidate for candidate in candidates if not candidate.excluded]
    if not available:
        return VisionSelectionResult(
            selected=None,
            candidates=candidates,
            selection_reason="all_candidates_near_placed",
        )

    if len(available) > 1 and hint_xy is not None:
        for candidate in available:
            base_xy = _base_xy(candidate.obj)
            candidate.distance_to_hint_m = hypot(base_xy[0] - hint_xy[0], base_xy[1] - hint_xy[1])
        selected = min(available, key=lambda candidate: candidate.distance_to_hint_m)
        selection_reason = "nearest_mapped_hint"
    else:
        selected = available[0]
        selection_reason = "first_available"

    selected.selected = True
    selected.reason = selection_reason
    for candidate in available:
        if candidate is not selected:
            candidate.reason = "not_selected"
    return VisionSelectionResult(
        selected=selected.obj,
        candidates=candidates,
        selection_reason=selection_reason,
    )


@dataclass(frozen=True)
class PlacementMeasurement:
    """落槽测量结构化结果（issue #310）：生产放置确认与补偿学习共用同一测量。"""

    measured: VisionObject | None  # 最近点块观测（基坐标米）；未检出为 None
    distance_m: float | None  # 最近点距期望槽位
    image_path: str | None  # 证据帧（含失败帧，供补偿会话落盘）
    failure: Literal["not_detected", "out_of_tolerance"] | None  # None=在槽
    # 最近点检测的像素候选（issue #673 归中双拍，#1333 强类型）：与 measured
    # 同帧同检测，光心归中的粗拍像素→世界解算复用（无重复投影）；单拍路径不消费
    pixel: ColorCandidate | None = None


class VisionService:
    """视觉服务。任务对象只调这里的方法，不关心后端与消歧细节。"""

    def __init__(
        self,
        vm: VmClient | None,
        backend: DetectBackend,
        logger=None,
        image_presentation: TaskImagePresentationPort | None = None,
        frame_source: FrameSource | None = None,
    ):
        self._vm = vm  # VM 采图连接（连接参数热更新/收尾用）；MVS 采图中为 None
        # 采图后端只在组合根经 create_frame_source 装配后注入（插拔规范 §3.2），
        # 本服务不 import 具体适配器、不自行挑选实现
        self._frame_source = frame_source
        self._backend = backend  # 检测接缝：唯一生产实现 OpenCVDetectBackend，Protocol 保留为测试缝
        self._opencv_backend = backend if isinstance(backend, OpenCVDetectBackend) else None
        self._image_presentation = image_presentation
        self._image_stage: TaskImageStage | None = None
        self._image_stage_paths: list[str] = []
        self._logger = logger  # AgentLogger | None
        self._tray_lines = TrayLineDetector()

    @contextmanager
    def image_stage(self, stage: TaskImageStage):
        """为一次既有视觉调用附加 GUI 展示阶段，不改变其业务语义。"""
        previous = self._image_stage
        previous_paths = self._image_stage_paths
        self._image_stage = stage
        self._image_stage_paths = []
        try:
            yield
        finally:
            self._image_stage = previous
            self._image_stage_paths = previous_paths

    def on_image_captured(self, image_path: str) -> None:
        """OpenCV 已取得原图时立即通知展示旁路。"""
        if self._image_presentation is not None and self._image_stage is not None:
            self._image_stage_paths.append(image_path)
            self._present(lambda: self._image_presentation.captured(self._image_stage, image_path, backend="opencv"))

    @property
    def is_connected(self) -> bool:
        return bool(self._frame_source is not None and self._frame_source.is_connected)

    def color_calibration_available(self) -> bool:
        """当前实际接线是否支持本地颜色标定。"""
        return self._opencv_backend is not None

    def position_prior_colors(self, required_colors: dict[str, set[str]]) -> dict[str, set[str]]:
        """返回各观察位可用于建立位置先验的颜色。

        只采纳存在本地颜色档案的经验（OpenCV 唯一检测后端）；返回集合沿用
        调用方传入的颜色表示，不改变正式检测策略。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("位置先验颜色查询需要 OpenCV 检测后端")
        return {
            waypoint: {
                color for color in colors if backend.color_profiles.profile_for(waypoint, to_en(color)) is not None
            }
            for waypoint, colors in required_colors.items()
        }

    async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
        """热更新视觉连接参数与采图目录。"""
        if self._vm is not None:
            await self._vm.apply_config(host=host, port=port, timeout=timeout, image_dir=image_dir)
        if self._frame_source is not None:
            self._frame_source.set_image_dir(image_dir)

    async def probe(self) -> bool:
        """探活当前采图设备。"""
        if self._frame_source is None:
            return False
        return await self._frame_source.probe()

    async def close(self) -> None:
        """终止关闭当前采图设备并释放底层资源。"""
        if self._frame_source is not None:
            await self._frame_source.close()

    # ─── 拍照 ───

    @logged("vision")
    async def capture_task_card(self) -> str:
        """触发任务卡拍照，返回新图片路径。"""
        if self._frame_source is None:
            raise RuntimeError("当前视觉服务未配置采图后端")
        image_path = await self._frame_source.capture()
        if self._image_presentation is not None and self._image_stage is not None and image_path:
            self._present(
                lambda: self._image_presentation.captured(
                    self._image_stage,
                    image_path,
                    backend=self._frame_source.backend_name,
                    raw_only=True,
                )
            )
        return image_path

    @logged("vision")
    async def capture_preview(self, dest_dir: str) -> str:
        """纯预览拍照：拍一张并覆盖写为固定文件名，返回目标路径（失败返回 ""）。

        供 GUI 各标定页移动面板"拍照确认视野"用，不触发任何标定流程。VM 拍照
        命名不可控（00_时间戳.jpeg/.jpg），拍完复制为固定名 _preview.<原扩展名>
        并删除原文件，避免图像目录被预览图堆积；同名覆写配合 /images/{filename}
        的 ETag 语义保证前端刷新。扩展名切换时清掉旧的另一变体，不留陈旧预览图。
        """
        import shutil
        from contextlib import suppress
        from pathlib import Path
        from uuid import uuid4

        src = await self.capture_task_card()
        if not src:
            return ""
        src_path = Path(src)
        suffix = src_path.suffix.lower()
        if suffix not in (".jpeg", ".jpg"):
            suffix = ".jpeg"
        dst_dir = Path(dest_dir)
        dst_path = dst_dir / f"_preview{suffix}"
        temporary = dst_path.with_name(f".{dst_path.name}.{uuid4().hex}.tmp")

        def _replace() -> None:
            try:
                shutil.copyfile(src_path, temporary)
                temporary.replace(dst_path)
                # 新图发布后再清旧扩展名，避免拍照期间正在显示的预览提前失效。
                for stale in dst_dir.glob("_preview.*"):
                    if stale != dst_path:
                        stale.unlink(missing_ok=True)
            finally:
                temporary.unlink(missing_ok=True)

        await asyncio.to_thread(_replace)
        if src_path != dst_path:
            with suppress(OSError):
                await asyncio.to_thread(src_path.unlink)
        return str(dst_path)

    # ─── 观察采图入口（#1333 方案 §4：探索编排层消费） ───

    @logged("vision")
    async def capture_observation(
        self,
        *,
        site: ObservationSite,
        stage: str,
        capture_pose: RobotPose,
        session_id: str,
        snapshot_revision: int,
    ) -> ObservationSnapshot:
        """唯一观察采图入口：采一帧原图落盘并立即检测，返回不可变快照。

        移动到位姿由调用方（探索编排层）负责——本服务不持有 robot（依赖保持
        现状）；``capture_pose`` 由调用方从机器人实测位姿读入传入。采图经注入
        的 FrameSource（VM CAPTURE / MVS 软触发），原图落盘沿用现有图片目录
        语义，image_path 即证据（本服务无独立证据写钩子，不新造存储）。
        session_id/snapshot_revision 由调用方分配（一局一个 session、快照版本
        随重拍递增）；内部构造快照后立即走 detect_observation 完成检测。
        """
        if self._frame_source is None:
            raise RuntimeError("当前视觉服务未配置采图后端")
        image_path = await self._frame_source.capture()
        if not image_path:
            raise FileNotFoundError("观察采图后未等到新图片")
        snapshot = ObservationSnapshot(
            session_id=session_id,
            snapshot_revision=snapshot_revision,
            site_id=site.site_id,
            waypoint=site.waypoint,
            stage=stage,
            image_path=image_path,
            captured_at=_utc_now_iso(),
            capture_pose=capture_pose,
            color_candidates=(),
            tray_slots=(),
            task_card_precheck=None,
            evidence_ids=(),
        )
        return await self.detect_observation(snapshot, site=site)

    @logged("vision")
    async def detect_observation(self, snapshot: ObservationSnapshot, *, site: ObservationSite) -> ObservationSnapshot:
        """对快照原图跑观察检测（不再次采图），返回填充检测字段的新快照。

        - 颜色候选：``ColorDetector.detect_all`` 生产接线（一次 imread 多色共享
          预处理，工作检测策略=仅档案无档案回退默认）；颜色口径固定九色
          （``BLOCK_PROFILE_COLORS``）——物块点与托盘点都检青/粉/棕，档案仍绑定
          waypoint 名（#1333 共识：档案绑定观察点不绑定运行时语义）。
        - 槽观测（仅托盘点）：全部九色候选像素→世界解算用槽底存档平面，与
          TrayLineDetector 槽线候选按中心距离容差融合——匹配上取槽线的
          line_quality/angle_deg（source=direct_line），无槽线支持的候选
          source=direct_color、line_quality=None；纯块色（青/粉/棕）候选同样
          解算进 tray_slots（slot_id="T_CYAN" 式缝键，形态合法但永不匹配六槽
          基线，归类层按独立方块解释）。块点为纯像素域：仅产出颜色候选，不
          做任何世界解算（槽/块世界解算归 agent 域 assessment 与多目测量，
          无需台面存档平面）。
        - ``task_card_precheck`` 恒为 None：任务卡链路另行填充。
        - 快照只携带原始证据（颜色候选带 candidate_id），不产出槽/块实体——
          槽/块实体分类归 agent 域 assessment（issue #1331 W1，快照不再做实体容器）。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("观察检测仅支持 OpenCV 视觉后端")
        stored = backend.stored_model()
        if stored is None:
            raise CalibrationNotReadyError("uncalibrated")
        validate_observation_pose(stored.model, snapshot.capture_pose)

        image = await asyncio.to_thread(cv2.imread, snapshot.image_path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {snapshot.image_path}")

        is_tray_site = "tray_area" in site.candidate_roles
        # 两种点位都检九色（托盘点复检帧的青/粉/棕候选进 tray_slots 供归类层按独立方块解释）
        colors = list(BLOCK_PROFILE_COLORS)
        detections_by_color = await asyncio.to_thread(backend.detection.detect_multi, image, colors, snapshot.waypoint)
        candidates = [det for color in colors for det in detections_by_color[color][0]]
        # 原始候选可追溯 ID 单点生成（issue #1331 W1）：session_id/snapshot_revision/index，
        # 供 agent 域候选关联与评估经 candidate_id 回链原始像素证据——禁止消费方各自拼 ID
        candidates = [
            replace(det, candidate_id=f"{snapshot.session_id}:{snapshot.snapshot_revision}:{index}")
            for index, det in enumerate(candidates)
        ]

        tray_slots: tuple[TraySlotObservation, ...] = ()
        if is_tray_site:
            slot_floor = stored.plane_archives.slot_floor_touch_z if stored.plane_archives else None
            if slot_floor is None:
                raise PlaneNotCalibratedError()
            line_candidates = await asyncio.to_thread(self._tray_lines.detect_tray_line_candidates, image, candidates)
            tray_slots = fuse_tray_slots(candidates, line_candidates, snapshot.capture_pose, stored.model, slot_floor)

        return replace(snapshot, color_candidates=tuple(candidates), tray_slots=tray_slots)

    # ─── 检测（原始列表，物体已带绝对坐标与 capture_pose） ───

    @logged("vision")
    async def detect_blocks(self, color: str, capture_pose: RobotPose, *, waypoint: str) -> list[BlockObject]:
        """检测源区指定颜色方块（绝对坐标，米）。waypoint 必填（颜色档案路由）。

        方块类检测走逐检测估高（#590）：每个方块当帧自带接触高度 z，
        块高差厘米级无需任何档案。
        """
        objects = await self._backend.detect(color, waypoint, capture_pose)
        return [self._wrap(obj, BlockObject, color, capture_pose) for obj in objects]

    @logged("vision")
    async def detect_trays(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
    ) -> list[TrayObject]:
        """检测目标区指定颜色托盘（绝对坐标，米）。

        槽检测用存档槽底平面解算 XY（放置精度主战场，存档比逐帧估计稳）；
        返回对象的 z = 槽底接触高度，放置深度按本块高度抬升——放置下压 =
        槽底 + 本块高度（#590），统一经 build_place_target 组装（issue #637）。
        """
        objects = await self._backend.detect(color, waypoint, capture_pose, plane=PLANE_SLOT_FLOOR)
        return [self._wrap_tray(obj, color, capture_pose, waypoint) for obj in objects]

    @logged("vision")
    async def detect_blocks_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
    ):
        """OpenCV 检测方块，并返回同次拍照的世界对象、像素检测与图片路径。"""
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose)
        batch.objects = [self._wrap(obj, BlockObject, color, capture_pose) for obj in batch.objects]
        return batch

    @logged("vision")
    async def capture_block_frame(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
    ) -> BlockFrameDetections:
        """只返回当前图像的像素候选和证据，不做单目 Z 解算（issue #1332 多目消费入口）。

        多目高度测量消费形态：拍照 + 像素检测；世界 XY 与接触高度统一由
        多目服务的射线三角化给出，本入口与逐检测估高链路无关。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("多目像素候选采集仅支持 OpenCV 视觉后端")
        batch = await backend.detect_block_pixels(color, waypoint, capture_pose)
        return BlockFrameDetections(
            image_path=batch.image_path,
            captured_at=_utc_now_iso(),
            capture_pose=capture_pose,
            detections=batch.detections,
        )

    @logged("vision")
    async def detect_trays_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
    ):
        """OpenCV 检测托盘，并返回同次拍照的世界对象、像素检测与图片路径。平面语义同 detect_trays。"""
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose, plane=PLANE_SLOT_FLOOR)
        batch.objects = [self._wrap_tray(obj, color, capture_pose, waypoint) for obj in batch.objects]
        return batch

    @logged("vision")
    async def detect_blocks_multi(
        self, colors: list[str], capture_pose: RobotPose, *, waypoint: str, plane: str | None = None
    ) -> dict[str, list[BlockObject]]:
        """一次拍照、同帧多色检测方块（issue #208 站位外循环建图），返回各色候选。

        检测输入是已拍照片，同帧多色天然支持（每站位只拍一张，一次 imread +
        一次多色检测共享预处理，issue #1028）。plane 语义（issue #1332）：
        None/PLANE_TABLE = 台面平面解算 XY（源区块，z 非块高）；
        PLANE_SLOT_FLOOR = 槽底平面（已放块近似，透视偏移最小）。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("同帧多色检测仅支持 OpenCV 视觉后端")
        try:
            batches = await backend.detect_colors(colors, waypoint, capture_pose, plane=plane)
        except Exception:
            self._publish_detection_failure()
            raise
        self._publish_batches(batches)
        return {
            color: [self._wrap(obj, BlockObject, color, capture_pose) for obj in batches[color].objects]
            for color in colors
        }

    @logged("vision")
    async def detect_trays_multi(
        self, colors: list[str], capture_pose: RobotPose, *, waypoint: str
    ) -> dict[str, list[TrayObject]]:
        """一次拍照、同帧多色检测目标区托盘，返回各色候选。

        平面/z 语义同 detect_trays（槽底存档平面解算 XY、z = 槽底接触高度）。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("同帧多色检测仅支持 OpenCV 视觉后端")
        try:
            batches = await backend.detect_colors(colors, waypoint, capture_pose, plane=PLANE_SLOT_FLOOR)
        except Exception:
            self._publish_detection_failure()
            raise
        self._publish_batches(batches)
        return {
            color: [self._wrap_tray(obj, color, capture_pose, waypoint) for obj in batches[color].objects]
            for color in colors
        }

    # ─── 高阶：消歧 + 绝对坐标，一步到位 ───

    @logged("vision")
    async def find_block(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> BlockObject | None:
        """找到源区目标方块（找不到返回 None）。hint_xy/exclude_near 原样转发详细接口。"""
        result = await self.find_block_detailed(
            color, capture_pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
        )
        return result.selected

    @logged("vision")
    async def find_tray(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> TrayObject | None:
        """找到真正的托盘色块（找不到返回 None）。hint_xy/exclude_near 原样转发详细接口。"""
        result = await self.find_tray_detailed(
            color, capture_pose, waypoint=waypoint, hint_xy=hint_xy, exclude_near=exclude_near
        )
        return result.selected

    @logged("vision")
    async def find_block_detailed(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        """定位方块并返回与正式业务完全同源的候选选择证据。

        hint_xy / exclude_near（issue #311）：建图先验与已放置排除集由调用方
        （任务二工作区）按场景传入，视觉不持有任务状态。
        """
        return await self._find_detailed(
            color,
            capture_pose,
            waypoint=waypoint,
            object_kind="block",
            hint_xy=hint_xy,
            exclude_near=exclude_near,
        )

    @logged("vision")
    async def find_tray_detailed(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        """定位托盘并返回同色排除距离、原因与最终选择。

        exclude_near（issue #310/#311）：调用方排除点（任务二已放置位置、补偿会话
        的会话内已放置落点等），走同一条 20mm 就近排除——排除算法全系统仅此一份，
        状态各归各。
        """
        return await self._find_detailed(
            color,
            capture_pose,
            waypoint=waypoint,
            object_kind="tray",
            hint_xy=hint_xy,
            exclude_near=exclude_near,
        )

    @logged("vision")
    async def measure_placement(
        self, block_color: str, capture_pose: RobotPose, *, waypoint: str, expected_xy: tuple[float, float]
    ) -> PlacementMeasurement:
        """落槽测量（逐检测估高；统一双帧复核，issue #193/#310）。

        生产放置确认与补偿学习共用的唯一落槽语义：同色块一局仅一块，
        最近点 + 槽位容差即结论。展示发布走既有 stage 机制：生产 stage 内发
        证据帧；补偿会话无 stage 天然不推首页展示（#294 契约不变）。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("落槽测量需要 OpenCV 检测后端")
        last_image_path: str | None = None
        for _ in range(2):
            try:
                batches = await backend.detect_colors([block_color], waypoint, capture_pose)
            except Exception:
                self._publish_detection_failure()
                raise
            self._publish_batches(batches)
            batch = batches[block_color]
            last_image_path = batch.image_path
            objects = batch.objects
            if not objects:
                continue  # 空检出：重拍一帧复核（单帧漏检不误判）
            # objects 与 detections 索引一一对齐（backend 解算时同步过滤，#673）；
            # 最近点及其像素同帧同检测，供归中双拍复用粗拍像素解算
            nearest_index = min(
                range(len(objects)), key=lambda i: hypot(objects[i].x - expected_xy[0], objects[i].y - expected_xy[1])
            )
            nearest = objects[nearest_index]
            distance = hypot(nearest.x - expected_xy[0], nearest.y - expected_xy[1])
            failure = None if distance <= _CONFIRM_SLOT_TOLERANCE_M else "out_of_tolerance"
            return PlacementMeasurement(
                measured=nearest,
                distance_m=distance,
                image_path=batch.image_path,
                failure=failure,
                pixel=batch.detections[nearest_index],
            )
        return PlacementMeasurement(measured=None, distance_m=None, image_path=last_image_path, failure="not_detected")

    # ─── 标定热更新（多高度标定完成/删除后由 store 订阅调用） ───

    def reload_camera_model(self) -> None:
        """热更新全局相机模型（透传后端）。"""
        self._backend.reload()

    def remove_camera_model(self) -> None:
        """全局相机模型整体失效（透传后端）。"""
        self._backend.remove()

    def table_plane_touch_z(self) -> float | None:
        """源区台面接触高度（放置深度按本块高度抬升用，#590）；未存档返回 None。"""
        backend = self._opencv_backend
        return backend.table_plane_touch_z() if backend is not None else None

    def slot_floor_touch_z(self) -> float | None:
        """槽底接触高度（找槽解算/归中双拍平面口径，issue #673）；未存档返回 None。"""
        backend = self._opencv_backend
        return backend.slot_floor_touch_z() if backend is not None else None

    def plane_revision(self) -> int:
        """当前平面存档 revision（#1397）。

        动作目标组装（build_*）据此校验「支持平面未过期」：调用方在观测/冻结
        时刻记录的 revision 与当前存档不一致 = 平面已重标定，旧坐标作废，必须
        抛错重算（不静默用旧值）。无平面存档抛 PlaneNotCalibratedError（现有
        无平面错误路径）。
        """
        return self._require_plane_archives(expected=None).revision

    def _require_plane_archives(self, expected: int | None) -> PlaneArchives:
        """平面存档读取闸：无存档抛 PlaneNotCalibratedError；expected 非 None 且与
        当前 revision 不一致抛 ValueError（revision 不一致必须抛错，#1397）。"""
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("平面存档查询需要 OpenCV 视觉后端")
        archives = backend.plane_archives()
        if archives is None:
            raise PlaneNotCalibratedError()
        if expected is not None and expected != archives.revision:
            raise ValueError(f"平面存档 revision 不一致：调用方期望 {expected}，当前 {archives.revision}")
        return archives

    def effective_model(self) -> GlobalCameraModel | None:
        """当前生效全局相机模型（backend 等效视图，含运行时畸变开关语义，#670 期 1）。

        归中双拍（issue #673）的 model_provider：与检测管线像素→世界解算用同一
        模型快照，两套解算不自相矛盾；未标定返回 None。
        """
        backend = self._opencv_backend
        stored = backend.stored_model() if backend is not None else None
        return stored.model if stored is not None else None

    # ─── 抓放目标组装（高度语义单点，issue #637 → #1332 逐实例化 → #1397 收口）───

    def build_pick_target(
        self,
        measurement: BlockMeasurement,
        *,
        press_m: float,
        expected_plane_revision: int | None = None,
        expected_height_revision: int | None = None,
    ) -> PickTarget:
        """抓取目标组装（方案 §7.2，#1397 收口）：z = 当前台面接触高度 + 块高 − press_m。

        顶面由当前平面存档（台面）与当前实例块高解算，不消费测量时的绝对顶面 Z；
        台面未标定抛 PlaneNotCalibratedError；height_m 缺失直接失败（无旧绝对 Z
        兜底）。measurement 来自 MultiViewHeightMeasurement（质量闸未过或高度缺失
        显式结构化失败）。press_m 由调用方显式传入（grip_press_m 是 config 热更新量，
        本服务不持 config）。expected_plane_revision 非 None 时与当前平面存档
        revision 不一致（平面已重标定）抛 ValueError——调用方须重观测，不静默用旧值。
        expected_height_revision 非 None 时与测量绑定的高度档案 revision 不一致
        （档案已重测/失效）抛 ValueError（#1399，与平面 revision 同形态）。
        实现顺序（#1397 评论）：先验证 instance_id → 支撑平面 revision → 高度
        revision → 质量闸 → 有限数值 → 顶面 → 构造 PickTarget。
        """
        if not measurement.instance_id:
            raise ValueError("物块测量缺少实例身份（instance_id），禁止构造抓取目标")
        archives = self._require_plane_archives(expected=expected_plane_revision)
        self._require_height_revision(measurement, expected_height_revision=expected_height_revision)
        return assemble_pick_target(
            measurement,
            press_m=press_m,
            table_touch_z_m=require_finite(archives.table_touch_z, "台面接触高度"),
        )

    def build_place_in_slot_target(
        self,
        tray: TrayObject,
        carried: BlockMeasurement,
        *,
        expected_plane_revision: int | None = None,
        expected_height_revision: int | None = None,
    ) -> PickTarget:
        """入槽目标组装（方案 §7.2，#1397 收口）：z = 槽底接触高度(tray.z) + 被放实例自身高度。

        tray.z 是检测时槽底存档平面解算值；expected_plane_revision 非 None 且与
        当前存档不一致抛 ValueError（平面已重标定 → tray 坐标整体作废，须重观测）。
        无平面存档抛 PlaneNotCalibratedError。expected_height_revision 非 None
        时校验被放块高度档案 revision（#1399，同平面形态）。
        实现顺序（#1397 评论）：先验证 instance_id → 支撑平面 revision → 高度
        revision → 质量闸 → 有限数值 → 顶面 → 构造 PickTarget。
        """
        if not carried.instance_id:
            raise ValueError("物块测量缺少实例身份（instance_id），禁止构造入槽目标")
        self._require_plane_archives(expected=expected_plane_revision)
        self._require_height_revision(carried, expected_height_revision=expected_height_revision)
        return assemble_place_in_slot_target(tray, carried)

    def build_place_on_block_target(
        self,
        support: BlockMeasurement,
        carried: BlockMeasurement,
        *,
        expected_plane_revision: int | None = None,
        expected_height_revision: int | None = None,
    ) -> PickTarget:
        """叠放目标组装（方案 §7.2，#1397 收口）：z = 承载实例顶面接触高度 + 被放实例自身高度。

        承载块顶面必须是当前重新观测的结果（调用方负责先 measure_instance），
        不沿用旧测量或原放置坐标。expected_plane_revision 非 None 时校验当前
        平面存档 revision（承载面测量与台面/槽底基准同局取证，不一致抛 ValueError）；
        None 时叠放组装不强制平面存档（支撑面 = 承载块顶面测量值，非存档平面）。
        expected_height_revision 非 None 时校验被放块高度档案 revision（#1399，
        同平面形态）。
        实现顺序（#1397 评论）：先验证 instance_id → 支撑平面 revision → 高度
        revision → 质量闸 → 有限数值 → 顶面 → 构造 PickTarget。
        """
        if not support.instance_id:
            raise ValueError("承载测量缺少实例身份（instance_id），禁止构造叠放目标")
        if not carried.instance_id:
            raise ValueError("物块测量缺少实例身份（instance_id），禁止构造叠放目标")
        if expected_plane_revision is not None:
            self._require_plane_archives(expected=expected_plane_revision)
        self._require_height_revision(carried, expected_height_revision=expected_height_revision)
        return assemble_place_on_block_target(support, carried)

    def build_recovery_target(
        self,
        carry: BlockMeasurement,
        *,
        x_m: float,
        y_m: float,
        angle_deg: float,
        support_top_z_m: float | None,
        table_touch_z_m: float,
        release_clearance_m: float,
        expected_plane_revision: int | None = None,
        expected_height_revision: int | None = None,
    ) -> PickTarget:
        """恢复目标组装（#1397）：z = 释放平面 + 块高 + release_clearance。

        释放平面 = support_top_z_m（承载顶面，已观测）优先，None 时回落
        table_touch_z_m（台面）；两者都缺失/无效（NaN/±inf）明确抛错，不用旧
        绝对 Z 兜底。XY/yaw 由调用方传入（原位放回用 PickOrigin.xy_m/angle_deg，
        安全释放用预配置候选 XY）。capacity 质量闸经 carry.require_executable；
        expected_plane_revision 非 None 时校验当前平面存档 revision（支撑平面与
        动作目标同局取证）。expected_height_revision 非 None 时校验被携带块高度
        档案 revision（#1399：恢复 Z 消费被携带块自身高度，档案已重测/失效 = 旧
        高度作废，禁止在未知高度上释放）。
        实现顺序（#1397 评论）：先验证 instance_id → 支撑平面 revision → 高度
        revision → 质量闸 → 有限数值 → 顶面 → 构造 PickTarget。
        """
        if not carry.instance_id:
            raise ValueError("物块测量缺少实例身份（instance_id），禁止构造恢复目标")
        if expected_plane_revision is not None:
            self._require_plane_archives(expected=expected_plane_revision)
        self._require_height_revision(carry, expected_height_revision=expected_height_revision)
        return assemble_recovery_target(
            carry,
            x_m=x_m,
            y_m=y_m,
            angle_deg=angle_deg,
            support_top_z_m=support_top_z_m,
            table_touch_z_m=table_touch_z_m,
            release_clearance_m=release_clearance_m,
        )

    # ─── 内部 ───

    @staticmethod
    def _require_height_revision(measurement: BlockMeasurement, *, expected_height_revision: int | None) -> None:
        """高度档案 revision 校验（#1399，与 ``expected_plane_revision`` 同形态）。

        ``expected_height_revision`` 非 None 时要求与测量绑定档案 revision
        （``BlockMeasurement.height_revision``）一致——调用方（step 恢复链）经
        ``BlockHeightService.height_revision`` 查询当前档案 revision 传入，不一致
        = 档案已重测/失效，旧高度作废（不静默用旧值）。测量未绑定档案
        （height_revision=None）且期望非 None = 绑定信息缺失，同样明确拒绝
        （不得在未知高度上释放）。
        """
        if expected_height_revision is None:
            return
        if measurement.height_revision != expected_height_revision:
            raise ValueError(
                f"高度档案 revision 不一致：调用方期望 {expected_height_revision}，"
                f"测量绑定 {measurement.height_revision}"
            )

    @staticmethod
    def _wrap(obj: VisionObject, cls, color: str, capture_pose: RobotPose):
        """绝对坐标包装为业务对象（带颜色与拍照位姿）。"""
        return cls(x=obj.x, y=obj.y, z=obj.z, angle=obj.angle, color=to_zh(color), capture_pose=capture_pose)

    def _wrap_tray(self, obj: VisionObject, color: str, capture_pose: RobotPose, waypoint: str) -> TrayObject:
        """托盘包装：z 已是槽底接触高度（#590），无需覆写。

        旧用途层时代此处把 z 覆写为槽内物块层 anchor_z（放置工作高度）；
        块高厘米级不固定后该常数不存在——放置深度 = 槽底 + 本块高度，
        由 build_place_target 单点组装（issue #637）。
        """
        return self._wrap(obj, TrayObject, color, capture_pose)

    async def _find_detailed(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        object_kind: str,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        try:
            if object_kind == "block":
                batch = await self.detect_blocks_with_evidence(color, capture_pose, waypoint=waypoint)
            else:
                batch = await self.detect_trays_with_evidence(color, capture_pose, waypoint=waypoint)
        except Exception:
            self._publish_detection_failure()
            raise
        result = self._select(batch.objects, hint_xy=hint_xy, pixels=batch.detections, exclude_near=exclude_near)
        result.image_path = batch.image_path
        result.plane = getattr(batch, "plane", None)
        result.color_profile = getattr(batch, "color_profile", None)
        result.calibration_pose = getattr(batch, "calibration_pose", None)
        result.capture_pose = getattr(batch, "capture_pose", capture_pose)
        result.displacement_xy_m = tuple(getattr(batch, "displacement_xy_m", (0.0, 0.0)))
        self._publish_selection(result)
        return result

    def _publish_batches(self, batches: dict) -> None:
        if self._image_presentation is None or self._image_stage is None:
            return
        grouped: dict[str, list[dict]] = {}
        for color, batch in batches.items():
            grouped.setdefault(batch.image_path, []).extend(
                [
                    {**_detection_payload(detection), "color": to_zh(color), "selection": "candidate", "reason": ""}
                    for detection in batch.detections
                ]
            )
        for image_path, detections in grouped.items():
            self._present(lambda: self._image_presentation.detections(self._image_stage, image_path, detections))

    def _publish_selection(self, result: VisionSelectionResult) -> None:
        if self._image_presentation is None or self._image_stage is None or not result.image_path:
            return
        detections = []
        for candidate in result.candidates:
            if candidate.pixel is None:
                continue
            selection = "excluded" if candidate.excluded else "selected" if candidate.selected else "candidate"
            detections.append(
                {**_detection_payload(candidate.pixel), "selection": selection, "reason": candidate.reason}
            )
        self._present(lambda: self._image_presentation.detections(self._image_stage, result.image_path, detections))

    def _present(self, action) -> None:
        """展示旁路失败只记日志，不能改变视觉业务路径。"""
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - GUI 是观察者，不得反向中断任务
            if self._logger is not None:
                self._logger.log("vision", "task_image_presentation_error", str(exc))

    def _publish_detection_failure(self) -> None:
        if self._image_presentation is None or self._image_stage is None:
            return
        for image_path in set(self._image_stage_paths):
            self._present(lambda: self._image_presentation.detection_failed(self._image_stage, image_path))

    def _select(
        self,
        objects: list[VisionObject],
        *,
        hint_xy: tuple[float, float] | None = None,
        pixels: list[ColorCandidate] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        return select_candidates(objects, hint_xy=hint_xy, pixels=pixels, exclude_near=exclude_near)

    def base_position(self, obj: VisionObject) -> tuple[float, float]:
        """公开：物体基坐标（任务二工作区记录放置结果用）。"""
        return _base_xy(obj)
