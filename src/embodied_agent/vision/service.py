# SPDX-License-Identifier: Apache-2.0
"""视觉服务对象：检测路由 + 同色消歧。

对上（任务对象）只暴露简单方法，内部按 vision_backend 路由到检测适配器
（VmDetectAdapter / OpenCVDetectBackend）。两适配器都输出绝对坐标（米），
消歧/占用比较在机器人基坐标系进行（不同拍照位姿下相机坐标不可比）。
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, replace
from math import hypot
from typing import Literal

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.logging_utils import logged
from embodied_agent.robot.placement.math import PickTarget
from embodied_agent.vision.backend import DetectBackend
from embodied_agent.vision.capture import FrameSource
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.opencv.backend import (
    PLANE_SLOT_BLOCK_TOP,
    PLANE_SLOT_FLOOR,
    CalibrationNotReadyError,
    OpenCVDetectBackend,
    OpenCVDetectionBatch,
    validate_observation_pose,
)
from embodied_agent.vision.opencv.origin_inspection import (
    CarriedInspection,
    CarriedInspectionPolicy,
    OriginInspection,
    OriginInspectionPolicy,
)
from embodied_agent.vision.opencv.origin_inspection import (
    inspect_carried_block as inspect_carried_block_sync,
)
from embodied_agent.vision.opencv.origin_inspection import (
    inspect_source_origin as inspect_source_origin_sync,
)
from embodied_agent.vision.surface_geometry import (
    CarriedObservationFrame,
    GeometryChangedError,
    ObservationSurface,
    OriginReference,
    SupportFootprint,
    SurfaceEvidencePolicy,
    SurfaceMeasurement,
    SurfaceMeasurePolicy,
    TaskGeometry,
    assess_block_surface,
    build_task_geometry,
    point_in_convex_polygon,
    project_footprint,
    stack_angle_delta_deg,
    stack_target,
)
from embodied_agent.vision.vm.client import VmClient
from embodied_agent.vision.vm.task_image import TaskImagePresentationPort, TaskImageStage
from robot_protocol.colors import to_en, to_zh
from robot_protocol.pose import RobotPose

# 消歧距离阈值（基坐标，米）：已放置方块 20mm 内的同色物体判定为"已放置的方块"
DISAMBIGUATE_THRESHOLD_M = 0.02
# 复检块落槽容差（米，issue #273）：检测噪声数 mm 之上、半槽间距（约 42mm）之下
_CONFIRM_SLOT_TOLERANCE_M = 0.02


# ─── 抓放目标高度组装纯函数（公式唯一实现，issue #637）───
# 输入已是标量，不做任何取数：VisionService.build_* 负责读存档（VM/未标定
# None 分支收在服务内部，调用方零取数）后委托这里；测试替身直接复用本组
# 纯函数注入数据，不复制公式（同一生产数学只锁一层）。


def assemble_pick_target(
    block: BlockObject,
    *,
    press_m: float | None,
    table_touch_z: float | None,
    block_height_m: float | None,
) -> PickTarget:
    """抓取目标高度组装（#590/#660 全触摸链）：z = 台面触摸 + 块高 − 下压量。

    台面存档 / 块高 / 下压量任一缺失（VM 后端、未标定或 config 缺省不下压）
    → 基础目标原 z 不动（XY/角度/拍照位姿透传 to_pick_target）。
    """
    target = block.to_pick_target()
    if table_touch_z is None or block_height_m is None or press_m is None:
        return target
    return replace(target, z=table_touch_z + block_height_m - press_m)


def assemble_place_target(tray: TrayObject, *, block_height_m: float | None, press_m: float | None) -> PickTarget:
    """放置目标高度组装（全触摸链）：z = 槽底(tray.z) + 块高 − 下压量。

    块高缺失（VM/未标定）→ 基础目标原 z 不动；press_m=None（config 未传）
    = 不下压但块高组装照常（既有行为，与 pick 侧 None 的「原 z 不动」不同：
    place 的 VM 边界已由块高缺失承载，None 只缺省压深）。下压量由吸盘弹性
    收缩吸收（与吸取侧同款物理语义）。
    """
    target = tray.to_place_target()
    if block_height_m is None:
        return target
    press = 0.0 if press_m is None else press_m
    return replace(target, z=tray.z + block_height_m - press)


def assemble_block_top_touch_z(table_touch_z: float | None, block_height_m: float | None) -> float | None:
    """块顶接触高度 = 台面触摸 + 块高（归中双拍平面口径，issue #673）；任一缺失 None。"""
    if table_touch_z is None or block_height_m is None:
        return None
    return table_touch_z + block_height_m


@dataclass
class SelectionCandidate:
    """一次定位中的单个候选及其消歧结论。"""

    index: int
    obj: VisionObject
    pixel: dict | None = None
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


def select_candidates(
    objects: list[VisionObject],
    *,
    hint_xy: tuple[float, float] | None = None,
    pixels: list[dict] | None = None,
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
    # 最近点检测的像素 dict（issue #673 归中双拍）：与 measured 同帧同检测，
    # 光心归中的粗拍像素→世界解算复用（无重复投影）；单拍路径不消费
    pixel: dict | None = None


def select_unique_candidate(
    objects: list[VisionObject],
    *,
    hint_xy: tuple[float, float] | None = None,
    pixels: list[dict] | None = None,
    exclude_near: list[tuple[float, float]] | None = None,
) -> VisionSelectionResult:
    """表面定位候选选择（issue #1813）：复用 select_candidates 全部排除/选择规则。

    附加语义：多候选可用且无 hint 时不用任意第一项——返回 selection_reason=
    "ambiguous"、selected=None，由调用方显式处理（抓取前颜色候选不唯一即停）。
    旧 find_block/find_tray 的 first_available 语义不变（增量接口，不改既有行为）。
    """
    result = select_candidates(objects, hint_xy=hint_xy, pixels=pixels, exclude_near=exclude_near)
    if result.selection_reason != "first_available":
        return result
    available = [candidate for candidate in result.candidates if not candidate.excluded]
    if len(available) <= 1:
        return result
    for candidate in available:
        candidate.selected = False
        candidate.reason = "ambiguous"
    return VisionSelectionResult(selected=None, candidates=result.candidates, selection_reason="ambiguous")


class VisionService:
    """视觉服务。任务对象只调这里的方法，不关心后端与消歧细节。"""

    def __init__(
        self,
        vm: VmClient | None,
        backend: DetectBackend,
        logger=None,
        image_presentation: TaskImagePresentationPort | None = None,
        frame_source: FrameSource | None = None,
        surface_measure_policy: SurfaceMeasurePolicy | None = None,
        surface_evidence_policy: SurfaceEvidencePolicy | None = None,
    ):
        self._vm = vm  # VM 检测/调试连接；MVS + OpenCV 组合中为 None
        # 采图后端只在组合根经 create_frame_source 装配后注入（插拔规范 §3.2），
        # 本服务不 import 具体适配器、不自行挑选实现
        self._frame_source = frame_source
        self._backend = backend  # 检测接缝：VmDetectAdapter / OpenCVDetectBackend
        self._opencv_backend = backend if isinstance(backend, OpenCVDetectBackend) else None
        self._image_presentation = image_presentation
        self._image_stage: TaskImageStage | None = None
        self._image_stage_paths: list[str] = []
        self._logger = logger  # AgentLogger | None
        # 表面测量复检门与层判别证据门（issue #1813）：组合根注入，缺省取工程初值；
        # 层判别门是检测角点系统偏差（实测 1~3.5mm，随背景/档案质量变化）的
        # 现场校准通道——真实渲染/现场验收后经此注入调整，不改代码
        self._surface_measure_policy = surface_measure_policy or SurfaceMeasurePolicy()
        self._surface_evidence_policy = surface_evidence_policy or SurfaceEvidencePolicy()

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

    def imaging_basis_available(self) -> bool:
        """当前采图后端是否支持成像基准标定。

        只有 MVS 直连采图能读相机节点；VM 采图的曝光/白平衡由 VisionMaster 内部
        管理，PC 侧无节点可写（与颜色标定能力同款声明式判定）。
        """
        return bool(getattr(self._frame_source, "imaging_basis_available", False))

    def _require_imaging_basis(self) -> None:
        if not self.imaging_basis_available():
            raise RuntimeError("当前采图后端不支持成像基准标定（需 MVS SDK 直连采图）")

    def imaging_basis(self) -> dict | None:
        """当前生效的成像基准（None = 自动档模式：相机连续自动 + 每拍先收敛）。"""
        self._require_imaging_basis()
        basis = self._frame_source.imaging_basis
        return basis.to_dict() if basis is not None else None

    async def calibrate_imaging_basis(self) -> dict:
        """现场一次性标定并锁定成像基准（issue #1926 需求 A）。

        用户主动触发；此刻相机应对着台面白纸/板面。标定后自动档关闭、全机位套用
        这份固定值，颜色档案跨帧跨机位才长期有效。
        """
        self._require_imaging_basis()
        basis = await self._frame_source.capture_imaging_basis()
        if self._logger is not None:
            self._logger.log(
                "imaging_basis",
                "calibrate",
                f"成像基准已标定并锁定：曝光 {basis.exposure_us:.0f}µs / 增益 {basis.gain_db:.2f}dB / "
                f"白平衡 R{basis.white_balance['Red']} G{basis.white_balance['Green']} B{basis.white_balance['Blue']}",
            )
        return basis.to_dict()

    async def clear_imaging_basis(self) -> bool:
        """删除成像基准档案并解锁定（回自动档模式）。返回是否原本存在档案。"""
        self._require_imaging_basis()
        removed = await self._frame_source.clear_imaging_basis()
        if self._logger is not None and removed:
            self._logger.log("imaging_basis", "clear", "成像基准已删除，相机回自动档模式")
        return removed

    def position_prior_colors(self, required_colors: dict[str, set[str]]) -> dict[str, set[str]]:
        """返回各观察位可用于建立位置先验的颜色。

        OpenCV 只采纳存在本地颜色档案的经验；VM 的颜色经验由 VisionMaster 内部
        管理，PC 无本地档案可查，因此保留全部请求颜色。返回集合沿用调用方传入的
        颜色表示，不改变正式检测策略。
        """
        if self._opencv_backend is None:
            return {waypoint: set(colors) for waypoint, colors in required_colors.items()}
        return {
            waypoint: {
                color
                for color in colors
                if self._opencv_backend.color_profiles.profile_for(waypoint, to_en(color)) is not None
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

    async def detect_raw(self, color: str):
        """裸检测（调试用）：不做区域包装与消歧，直接返回 VM 的 DetectResult（相机系 mm）。"""
        if self._vm is None:
            raise RuntimeError("当前视觉方案未启用 VisionMaster 裸检测")
        return await self._vm.detect_objects(color)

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
        import asyncio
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
        self, colors: list[str], capture_pose: RobotPose, *, waypoint: str
    ) -> dict[str, list[BlockObject]]:
        """一次拍照、同帧多色检测源区方块（issue #208 站位外循环建图），返回各色候选。

        OpenCV 后端检测输入是已拍照片，同帧多色天然支持（每站位只拍一张）；
        VM 后端协议限制（裸颜色命令即触发一次拍照，协议 V2.0）无同帧多色能力——
        逐色走 detect_blocks 旧路径，拍照/移动次数与重构前一致（VM 后端行为不变）。
        已放块与源区块同为方块类，统一逐检测估高（#590，用途层已退役）。
        """
        backend = self._opencv_backend
        if backend is None:
            return {color: await self.detect_blocks(color, capture_pose, waypoint=waypoint) for color in colors}
        try:
            batches = await backend.detect_colors(colors, waypoint, capture_pose)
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

        平面/z 语义同 detect_trays（槽底存档平面解算 XY、z = 槽底接触高度）；
        VM 后端逐色旧路径说明见 detect_blocks_multi。
        """
        backend = self._opencv_backend
        if backend is None:
            return {color: await self.detect_trays(color, capture_pose, waypoint=waypoint) for color in colors}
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
    async def confirm_placed(
        self,
        tray_color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        block_color: str | None = None,
        expected_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> bool:
        """放置后复测。

        OpenCV 后端且给出块色与预期槽位（issue #273 复检升级）：走落槽测量
        （issue #310，与补偿学习共用）——在槽位容差内 = 成功；检出但在别处 =
        误放失败（位置真相，不重试）；未检出 = 双帧复核皆空才判失败。
        否则维持旧口径：T_ 色块被遮挡/消失 = 放置成功；仍清晰可见 = 疑似未放上。
        空检出双帧确认（issue #193）：放置确认与托盘检测共用的检测器并不稳健，
        单帧漏检会把"放置失败"误判为成功（带块上移/空中掉落场景的复检盲区）。
        exclude_near（issue #311）：调用方（任务二工作区）传入的已放置排除集，
        旧口径路径经 find_tray 走同一条 20mm 就近排除。
        """
        if self._opencv_backend is not None and block_color is not None and expected_xy is not None:
            measurement = await self.measure_placement(
                block_color, capture_pose, waypoint=waypoint, expected_xy=expected_xy
            )
            return measurement.failure is None
        tray = await self.find_tray(tray_color, capture_pose, waypoint=waypoint, exclude_near=exclude_near)
        if tray is not None:
            return False
        retry = await self.find_tray(tray_color, capture_pose, waypoint=waypoint, exclude_near=exclude_near)
        return retry is None

    @logged("vision")
    async def measure_placement(
        self, block_color: str, capture_pose: RobotPose, *, waypoint: str, expected_xy: tuple[float, float]
    ) -> PlacementMeasurement:
        """落槽测量（落槽块顶已知平面；统一双帧复核，issue #193/#310）。

        生产放置确认与补偿学习共用的唯一落槽语义：同色块一局仅一块，
        最近点 + 槽位容差即结论。OpenCV 专属能力（调用方前置校验后端）。
        展示发布走既有 stage 机制：生产 stage 内发证据帧；补偿会话无 stage
        天然不推首页展示（#294 契约不变）。

        解算平面 = 落槽块顶已知平面（槽底存档 + 块高，2026-09-25 红块事故修复）：
        块在槽内高度物理已知，掩码面积亏蚀（反光/斑驳）只脏 z 通道，不再经偏轴
        视差漏进 xy——修复前实测亏蚀 30% 下 xy 偏 ~9mm、z 低 ~52mm。存档缺省
        （模块 2 未标定窗口期）降级回逐检测估高原路径。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("落槽测量需要 OpenCV 后端（VM 后端无逐检测估高能力）")
        plane = PLANE_SLOT_BLOCK_TOP if backend.slot_block_top_touch_z() is not None else None
        last_image_path: str | None = None
        for _ in range(2):
            try:
                batches = await backend.detect_colors([block_color], waypoint, capture_pose, plane=plane)
            except Exception:
                self._publish_detection_failure()
                raise
            self._publish_batches(batches)
            batch = batches[block_color]
            last_image_path = batch.image_path
            objects = batch.objects
            if not objects:
                # 复检默认范围再认（2026-09-27 紫块事故族）：档案链空检出 → 默认阈值
                # 同帧复检，全帧唯一候选才采纳（防同色串色）；远处候选由下游位置门
                # 如实判（归中层的期望先验门会降级粗拍结果）。无果维持重拍复核。
                fallback = await backend.detect_placement_default_prior(
                    block_color,
                    waypoint,
                    capture_pose,
                    plane_touch_z=backend.slot_block_top_touch_z(),
                    image_path=batch.image_path,
                )
                if fallback is not None:
                    batches[block_color] = fallback
                    batch = fallback
                    objects = fallback.objects
                    if self._logger is not None:
                        self._logger.log(
                            "vision",
                            "default_prior_fallback",
                            f"{block_color} 落槽复检档案链空检出，默认阈值回退命中 "
                            f"({objects[0].x * 1000:.1f},{objects[0].y * 1000:.1f})mm",
                        )
                    self._publish_batches({block_color: fallback})
                else:
                    continue  # 空检出：重拍一帧复核（单帧漏检不误判）
            # objects 与 detections 索引一一对齐（backend 解算时同步过滤，#673）；
            # 最近点及其像素同帧同检测，供归中双拍复用粗拍像素解算
            nearest_index = min(
                range(len(objects)), key=lambda i: hypot(objects[i].x - expected_xy[0], objects[i].y - expected_xy[1])
            )
            nearest = objects[nearest_index]
            distance = hypot(nearest.x - expected_xy[0], nearest.y - expected_xy[1])
            failure = None if distance <= _CONFIRM_SLOT_TOLERANCE_M else "out_of_tolerance"
            if failure is not None:
                self._log_recheck_failure(
                    "落槽测量", expected_xy, nearest, distance, _CONFIRM_SLOT_TOLERANCE_M, failure
                )
            return PlacementMeasurement(
                measured=nearest,
                distance_m=distance,
                image_path=batch.image_path,
                failure=failure,
                pixel=batch.detections[nearest_index],
            )
        return PlacementMeasurement(measured=None, distance_m=None, image_path=last_image_path, failure="not_detected")

    # ─── 等高任务几何（issue #1813 工包 C）：快照冻结 / 表面定位 / 表面测量 ───

    def geometry_snapshot(self) -> TaskGeometry:
        """冻结当前任务几何（模型 + 平面存档 + 指纹）；任务开始调用一次。

        模型未发布报 CalibrationNotReadyError；平面存档缺项/块高非正由纯层
        build_task_geometry 显式报错。恢复/继续任务前必须 validate_geometry
        校验，跨版本混用解算被指纹闸禁止。
        """
        backend = self._require_surface_backend()
        stored = backend.stored_model()
        if stored is None:
            raise CalibrationNotReadyError("uncalibrated")
        return build_task_geometry(stored)

    def validate_geometry(self, geometry: TaskGeometry) -> None:
        """校验几何快照仍与当前模型一致；指纹不符抛 GeometryChangedError。"""
        backend = self._opencv_backend
        current = backend.fingerprint() if backend is not None else None
        if current is None or current != geometry.fingerprint:
            raise GeometryChangedError(
                "任务几何快照已失效（相机模型或平面存档已换版），请重新 geometry_snapshot() 冻结"
            )

    def surface_tasks_available(self) -> bool:
        """当前接线是否支持等高任务几何（OpenCV 后端 + 模型 + 平面存档齐备）。

        任务预检层面可查询能力（VM 后端 False）；VM 仍可作 CAPTURE 来源，
        其六色 N+0 旧路径保留——新增色或 block 目标报 unsupported_backend 的
        任务侧裁决归编排层（D/E 接线）。
        """
        backend = self._opencv_backend
        if backend is None:
            return False
        stored = backend.stored_model()
        if stored is None or stored.plane_archives is None:
            return False
        archives = stored.plane_archives
        return archives.slot_floor_touch_z is not None and archives.table_touch_z is not None

    def _require_surface_backend(self) -> OpenCVDetectBackend:
        """表面几何路径需要 OpenCV 后端（VM 无全局相机模型概念，明确报错）。"""
        if self._opencv_backend is None:
            raise RuntimeError("等高任务几何需要 OpenCV 检测后端（VM 后端无全局相机模型）")
        return self._opencv_backend

    @logged("vision")
    async def find_block_on_surface(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        hint_xy: tuple[float, float] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        """按任务几何在指定表面定位方块（issue #1813；SLOT 表面属托盘域，抛 ValueError）。

        接触高度 = geometry.contact_z(surface)（已知支撑面定位，替代逐检测估高）；
        候选选择走 select_unique_candidate——多候选且无 hint 时 ambiguous，
        不用任意第一项。
        """
        if surface is ObservationSurface.SLOT:
            raise ValueError("find_block_on_surface 不接受 SLOT 表面（托盘槽面检测走 find_tray 既有路径）")
        backend = self._require_surface_backend()
        self.validate_geometry(geometry)
        try:
            batch = await backend.detect_on_surface(color, waypoint, capture_pose, geometry=geometry, surface=surface)
        except Exception:
            self._publish_detection_failure()
            raise
        objects = [self._wrap(obj, BlockObject, color, capture_pose) for obj in batch.objects]
        result = select_unique_candidate(objects, hint_xy=hint_xy, pixels=batch.detections, exclude_near=exclude_near)
        result.image_path = batch.image_path
        result.plane = batch.plane
        result.color_profile = batch.color_profile
        result.calibration_pose = batch.calibration_pose
        result.capture_pose = batch.capture_pose
        result.displacement_xy_m = tuple(batch.displacement_xy_m)
        self._publish_selection(result)
        return result

    @logged("vision")
    async def detect_blocks_on_surface(
        self,
        colors: list[str],
        capture_pose: RobotPose,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
    ) -> dict[str, OpenCVDetectionBatch]:
        """一次拍照、同帧多色、按任务几何固定接触高度检测方块（板观测块锚点用）。

        返回各色检测批次（objects 已包装 BlockObject、detections 携带像素角点），
        层判别由调用方（observe_board）按 SurfaceEvidencePolicy 裁决——本方法
        只做检测与解算，不持板锚点语义。
        """
        if surface is ObservationSurface.SLOT:
            raise ValueError("detect_blocks_on_surface 不接受 SLOT 表面（方块不在槽面印刷层）")
        backend = self._require_surface_backend()
        self.validate_geometry(geometry)
        try:
            batches = await backend.detect_colors_on_surface(
                colors, waypoint, capture_pose, geometry=geometry, surface=surface
            )
        except Exception:
            self._publish_detection_failure()
            raise
        for color, batch in batches.items():
            batch.objects = [self._wrap(obj, BlockObject, color, capture_pose) for obj in batch.objects]
        self._publish_batches(batches)
        return batches

    @logged("vision")
    async def measure_block_on_surface(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        expected_xy: tuple[float, float],
        support: SupportFootprint | None = None,
        reference_angle_deg: float | None = None,
    ) -> SurfaceMeasurement:
        """表面测量（issue #1813）：检测 → 双帧复核 → 最近点 → 层判别 → 复检门。

        复检门（SurfaceMeasurePolicy 构造注入，中心门 20mm/角 15°/足迹 1mm）：
        中心误差 ≤20mm（2026-09-27 赛前夜自 10mm 放宽，演变史见 policy 注释）；
        上层块角差 ≤15°（mod 90 语义，超门记完成——歪块）；承载足迹在场时四角
        全部落在承载足迹内（±1mm）。
        入槽复检经 reference_angle_deg 传当步槽建档角（issue #1892：槽/块两链
        各自亚度级准，跨链比角有意义——+3° 级扭转若再发生第一步即拦下）。
        层判别证据不足返回 layer_unresolved，不升级成实测高度。

        空检出受控回退（issue #1891/#1890）：档案链空检出时同帧两段复检——默认阈值
        （default_prior）与档案范围放宽 aspect 的位置先验档（profile_prior，带世界
        尺寸门）；expected±20mm 内唯一候选才采纳；无果维持原重拍复核与 not_detected
        语义。
        """
        if surface is ObservationSurface.SLOT:
            raise ValueError("measure_block_on_surface 不接受 SLOT 表面（槽面印刷层无块可测）")
        backend = self._require_surface_backend()
        self.validate_geometry(geometry)
        policy = self._surface_measure_policy
        last_image_path: str | None = None
        fallback_used: str | None = None
        for _ in range(2):
            try:
                batch = await backend.detect_on_surface(
                    color, waypoint, capture_pose, geometry=geometry, surface=surface
                )
            except Exception:
                self._publish_detection_failure()
                raise
            self._publish_batches({color: batch})
            last_image_path = batch.image_path
            objects = batch.objects
            if not objects:
                # 受控回退（issue #1891 + ADR 0030-4）：档案链空检出 → 默认阈值同帧
                # 复检，全帧唯一候选即采纳（先验位置不再否决）；无果仍走重拍复核
                fallback = await backend.detect_on_surface_default_prior(
                    color,
                    waypoint,
                    capture_pose,
                    geometry=geometry,
                    surface=surface,
                    image_path=batch.image_path,
                )
                if fallback is not None:
                    batch = fallback
                    objects = fallback.objects
                    fallback_used = fallback.color_profile
                    self._publish_batches({color: fallback})
                    if self._logger is not None:
                        self._logger.log(
                            "vision",
                            "default_prior_fallback",
                            f"{color} 档案链空检出，默认阈值位置先验回退命中 "
                            f"({objects[0].x * 1000:.1f},{objects[0].y * 1000:.1f})mm",
                        )
                else:
                    continue  # 空检出：重拍一帧复核（单帧漏检不误判，issue #193）
            nearest_index = min(
                range(len(objects)), key=lambda i: hypot(objects[i].x - expected_xy[0], objects[i].y - expected_xy[1])
            )
            nearest = objects[nearest_index]
            pixel = batch.detections[nearest_index]
            wrapped = self._wrap(nearest, BlockObject, color, capture_pose)
            distance = hypot(nearest.x - expected_xy[0], nearest.y - expected_xy[1])
            corners_px = [(float(px[0]), float(px[1])) for px in pixel["corners_px"]]
            assessment = assess_block_surface(
                corners_px,
                color=color,
                capture_pose=capture_pose,
                geometry=geometry,
                surface=surface,
                policy=self._surface_evidence_policy,
            )
            failure = None
            if assessment.status != "confirmed" and self._logger is not None:
                # 层判别只作诊断证据、不再当失败判据（2026-09-24 现场裁决）：层间
                # 区分度 9%（S 与 S+H 差 29.5mm 高度）与实测散布同量级，判不出层
                # 不等于放错——「块是否落在期望位」由位置门裁决。诊断量落日志可回溯
                alternatives = " ".join(
                    f"{name}={value * 1000:.2f}mm" for name, value in assessment.alternative_edge_errors_m.items()
                )
                self._logger.log(
                    "vision",
                    "layer_diagnostic",
                    f"{color}@{surface.value} 层判别未确认（{assessment.reason}）："
                    f"期望层 RMS {assessment.edge_error_m * 1000:.2f}mm 替代层 {alternatives or '无'}",
                )
            if distance > policy.center_tolerance_m:
                failure = "position_out_of_tolerance"  # ADR 0030：位置门与角度门分立
            angle_delta: float | None = None
            if failure is None and support is None and reference_angle_deg is not None:
                # 入槽复检角度门（issue #1892）：块复检角 vs 当步槽建档角
                angle_delta = stack_angle_delta_deg(wrapped.angle, reference_angle_deg)
                if abs(angle_delta) > policy.angle_tolerance_deg:
                    failure = "angle_out_of_tolerance"
            if failure is None and support is not None:
                angle_delta = stack_angle_delta_deg(wrapped.angle, support.angle_deg)
                if abs(angle_delta) > policy.angle_tolerance_deg:
                    failure = "angle_out_of_tolerance"
                else:
                    corners_xy = project_footprint(
                        corners_px, capture_pose=capture_pose, geometry=geometry, surface=surface
                    )
                    if not all(
                        point_in_convex_polygon(corner, support.corners_xy_m, margin_m=policy.footprint_margin_m)
                        for corner in corners_xy
                    ):
                        failure = "out_of_footprint"
            if failure is not None:
                self._log_recheck_failure(
                    "表面复检",
                    expected_xy,
                    nearest,
                    distance,
                    policy.center_tolerance_m,
                    failure,
                    angle_delta_deg=angle_delta,
                    reference_angle_deg=reference_angle_deg,
                    angle_tolerance_deg=policy.angle_tolerance_deg,
                )
            return SurfaceMeasurement(
                surface=surface,
                selected=wrapped,
                pixel=pixel,
                image_path=batch.image_path,
                distance_m=distance,
                assessment=assessment,
                failure=failure,
                angle_delta_deg=angle_delta,
                fallback=fallback_used,
            )
        return SurfaceMeasurement(
            surface=surface,
            selected=None,
            pixel=None,
            image_path=last_image_path,
            distance_m=None,
            assessment=None,
            failure="not_detected",
        )

    def _log_recheck_failure(
        self,
        tag: str,
        expected_xy: tuple[float, float],
        measured,
        distance_m: float,
        tolerance_m: float,
        failure: str,
        *,
        angle_delta_deg: float | None = None,
        reference_angle_deg: float | None = None,
        angle_tolerance_deg: float | None = None,
    ) -> None:
        """复检判失败的结构化日志（issue #1889 + #1921 补角度门字段）。

        2026-09-21 实锤：114mm 假超差纯日志不可读，需三方交叉才能复原——
        测错了对象（红托盘槽）与真放置偏差从日志上无从区分。
        2026-09-24 实锤：五次停机全挂角度门，但日志只打距离四值，
        「distance 2.1mm 容差门 10mm」字样误导排查——角度门触发时必须同时
        打 angle_delta/参考角/角度门值（ADR 0030 影响面）。
        """
        if self._logger is None:
            return
        angle_note = ""
        if angle_delta_deg is not None and reference_angle_deg is not None:
            angle_note = (
                f" angle_delta {angle_delta_deg:+.2f}° 参考角 {reference_angle_deg:+.2f}° "
                f"角度门 {angle_tolerance_deg:.0f}°"
            )
        self._logger.log(
            "vision",
            "recheck_failed",
            f"{tag}: failure={failure} "
            f"expected ({expected_xy[0] * 1000:.1f},{expected_xy[1] * 1000:.1f})mm "
            f"measured ({measured.x * 1000:.1f},{measured.y * 1000:.1f})mm "
            f"distance {distance_m * 1000:.1f}mm 容差门 {tolerance_m * 1000:.0f}mm" + angle_note,
        )

    # ─── 原位/携带检查（issue #1813 工包 C：算法在 opencv/origin_inspection）───

    @logged("vision")
    async def inspect_source_origin(
        self,
        reference: OriginReference,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        geometry: TaskGeometry,
        policy: OriginInspectionPolicy | None = None,
    ) -> OriginInspection:
        """源区原位检查（issue #1813）：采一帧与基准帧比对，四态裁决。

        算法在 opencv/origin_inspection（CPU 密集，to_thread 卸载）；基准与
        当前几何必须同版（reference 指纹前置校验）；采图后复核指纹——中途
        换版即弃帧报 GeometryChangedError。
        """
        backend = self._require_surface_backend()
        if reference.geometry_fingerprint != geometry.fingerprint:
            raise GeometryChangedError("原位基准与当前任务几何不同版，无法比对（请重新冻结基准）")
        self.validate_geometry(geometry)
        validate_observation_pose(geometry.model, capture_pose)
        image_path = await self.capture_task_card()
        if not image_path:
            return OriginInspection(
                state="unknown",
                image_path="",
                capture_pose=capture_pose,
                geometry_fingerprint=geometry.fingerprint,
                reason="拍照未取得图像",
            )
        self.validate_geometry(geometry)
        return await asyncio.to_thread(
            inspect_source_origin_sync,
            reference=reference,
            current_image_path=image_path,
            capture_pose=capture_pose,
            waypoint=waypoint,
            geometry=geometry,
            detection=backend.detection,
            policy=policy,
        )

    @logged("vision")
    async def inspect_carried_block(
        self,
        color: str,
        captures: tuple[CarriedObservationFrame, CarriedObservationFrame],
        *,
        geometry: TaskGeometry,
        policy: CarriedInspectionPolicy | None = None,
    ) -> CarriedInspection:
        """携带块检查（issue #1813）：两观察帧纯图像解析（帧已拍好，不采图）。"""
        backend = self._require_surface_backend()
        self.validate_geometry(geometry)
        return await asyncio.to_thread(
            inspect_carried_block_sync,
            color=color,
            captures=captures,
            geometry=geometry,
            detection=backend.detection,
            policy=policy,
        )

    # ─── 标定热更新（多高度标定完成/删除后由 store 订阅调用） ───

    def reload_camera_model(self) -> None:
        """热更新全局相机模型（透传后端；VM 后端空实现）。"""
        self._backend.reload()

    def remove_camera_model(self) -> None:
        """全局相机模型整体失效（透传后端；VM 后端空实现）。"""
        self._backend.remove()

    def table_plane_touch_z(self) -> float | None:
        """源区台面接触高度（放置深度按本块高度抬升用，#590）；VM 后端返回 None。"""
        backend = self._opencv_backend
        return backend.table_plane_touch_z() if backend is not None else None

    def slot_floor_touch_z(self) -> float | None:
        """槽底接触高度（找槽解算平面/归中双拍平面口径，issue #673）；VM 后端/未存档返回 None。"""
        backend = self._opencv_backend
        return backend.slot_floor_touch_z() if backend is not None else None

    def slot_block_top_touch_z(self) -> float | None:
        """落槽块顶接触高度（槽底存档 + 块高；复检解算/归中已知平面，2026-09-25 红块事故）。

        VM 后端/任一存档缺省返回 None——调用方降级回槽底/估高平面（模块 2 未
        标定窗口期能力边界）。
        """
        backend = self._opencv_backend
        return backend.slot_block_top_touch_z() if backend is not None else None

    def effective_model(self) -> GlobalCameraModel | None:
        """当前生效全局相机模型（backend 等效视图，含运行时畸变开关语义，#670 期 1）。

        归中双拍（issue #673）的 model_provider：与检测管线像素→世界解算用同一
        模型快照，两套解算不自相矛盾；VM 后端/未标定返回 None。
        """
        backend = self._opencv_backend
        stored = backend.stored_model() if backend is not None else None
        return stored.model if stored is not None else None

    def block_height_m(self) -> float | None:
        """块高（全触摸链差分：anchor 块顶触摸 − 台面触摸，issue #660；锚定台面
        口径 2026-09-25——标定块摆在工作台台面上）；VM 后端返回 None。"""
        backend = self._opencv_backend
        return backend.block_height_m() if backend is not None else None

    # ─── 抓放目标组装（高度语义单点，issue #637）───

    def build_pick_target(self, block: BlockObject, *, press_m: float | None) -> PickTarget:
        """抓取目标组装：z = 台面触摸 + 块高 − press_m（#590/#660 全触摸链）。

        台面存档/块高任一缺失（VM 后端或未标定）或 press_m=None（config 缺省
        不下压）→ 原 z 不动。press_m 由调用方显式传入（grip_press_m 是 config
        热更新量，本服务不持有 config）；取数收在服务内部，调用方零取数
        （issue #637：装配步/补偿学习/放置校正教学共用此单点）。
        """
        return assemble_pick_target(
            block,
            press_m=press_m,
            table_touch_z=self.table_plane_touch_z(),
            block_height_m=self.block_height_m(),
        )

    def build_place_target(self, tray: TrayObject, *, press_m: float | None = None) -> PickTarget:
        """放置目标组装：z = 槽底(tray.z) + 块高 − press_m；块高缺失（VM/未标定）
        → 原 z 不动，press_m 缺省 None = 不下压但组装照常。press_m 由调用方
        显式传入（place_press_m 是 config 热更新量，本服务不持有 config；与
        build_pick_target 同款取数口径，issue #637）。
        """
        return assemble_place_target(tray, block_height_m=self.block_height_m(), press_m=press_m)

    def build_stack_target(
        self, support: BlockObject, *, geometry: TaskGeometry, press_m: float | None = None
    ) -> PickTarget:
        """叠放目标组装（issue #1813）：z = 承载块顶接触高度 + 块高 − press_m（放下时
        新块底贴承载顶、杯尖在新块顶；下压量同享 place_press_m，None = 不减组装照常）。
        数学单点在 surface_geometry.stack_target（纯层）；承载观测必须由同一 geometry
        的 SUPPORT_BLOCK 表面解算产出（1e-9 字段契约）。
        """
        return stack_target(support, geometry, press_m=press_m)

    def block_top_touch_z(self) -> float | None:
        """块顶接触高度 = 台面触摸 + 块高（issue #673 归中双拍平面口径）；任一缺失返回 None。"""
        return assemble_block_top_touch_z(self.table_plane_touch_z(), self.block_height_m())

    # ─── 内部 ───

    @staticmethod
    def _wrap(obj: VisionObject, cls, color: str, capture_pose: RobotPose):
        """绝对坐标包装为业务对象（带颜色与拍照位姿）。"""
        return cls(x=obj.x, y=obj.y, z=obj.z, angle=obj.angle, color=to_zh(color), capture_pose=capture_pose)

    def _wrap_tray(self, obj: VisionObject, color: str, capture_pose: RobotPose, waypoint: str) -> TrayObject:
        """托盘包装：OpenCV 后端 z 已是槽底接触高度（#590），无需覆写。

        旧用途层时代此处把 z 覆写为槽内物块层 anchor_z（放置工作高度）；
        块高厘米级不固定后该常数不存在——放置深度 = 槽底 + 本块高度，
        由 build_place_target 单点组装（issue #637）。VM 后端 z = work_z
        （无模型概念，不覆写）。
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
        if self._opencv_backend is None:
            if object_kind == "block":
                objects = await self.detect_blocks(color, capture_pose, waypoint=waypoint)
            else:
                objects = await self.detect_trays(color, capture_pose, waypoint=waypoint)
            return self._select(objects, hint_xy=hint_xy, exclude_near=exclude_near)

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
                    {**detection, "color": to_zh(color), "selection": "candidate", "reason": ""}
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
            detections.append({**candidate.pixel, "selection": selection, "reason": candidate.reason})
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
        pixels: list[dict] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        return select_candidates(objects, hint_xy=hint_xy, pixels=pixels, exclude_near=exclude_near)

    def base_position(self, obj: VisionObject) -> tuple[float, float]:
        """公开：物体基坐标（任务二工作区记录放置结果用）。"""
        return _base_xy(obj)
