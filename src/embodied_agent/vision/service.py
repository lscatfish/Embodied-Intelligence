"""视觉服务对象：检测路由 + 同色消歧。

对上（任务对象）只暴露简单方法，内部按 vision_backend 路由到检测适配器
（VmDetectAdapter / OpenCVDetectBackend）。两适配器都输出绝对坐标（米），
消歧/占用比较在机器人基坐标系进行（不同拍照位姿下相机坐标不可比）。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from math import hypot
from typing import Literal

from embodied_agent.calibration.board_pose import SlotObservation
from embodied_agent.calibration.compensation import wrap_yaw_deviation_deg
from embodied_agent.calibration.homography_catalog import PURPOSE_TRAY_BLOCK_TOP, PURPOSE_TRAY_FLOOR
from embodied_agent.logging_utils import logged
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.backend import DetectBackend
from embodied_agent.vision.colors import to_en, to_zh
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
from embodied_agent.vision.task_image import TaskImagePresentationPort, TaskImageStage
from embodied_agent.vision.vm_client import VmClient

# 消歧距离阈值（基坐标，米）：已放置方块 20mm 内的同色物体判定为"已放置的方块"
DISAMBIGUATE_THRESHOLD_M = 0.02
# 复检块落槽容差（米，issue #273）：检测噪声数 mm 之上、半槽间距（约 42mm）之下
_CONFIRM_SLOT_TOLERANCE_M = 0.02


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
    layer: str | None = None
    purpose: str | None = None  # 解算所用层的用途文件夹（issue #159）
    color_profile: str | None = None
    calibration_pose: RobotPose | None = None
    capture_pose: RobotPose | None = None
    displacement_xy_m: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class PlacementMeasurement:
    """落槽测量结构化结果（issue #310）：生产放置确认与补偿学习共用同一测量。"""

    measured: VisionObject | None  # 最近点块观测（基坐标米）；未检出为 None
    distance_m: float | None  # 最近点距期望槽位
    image_path: str | None  # 证据帧（含失败帧，供补偿会话落盘）
    failure: Literal["not_detected", "out_of_tolerance"] | None  # None=在槽


class WorldState:
    """已放置状态（基坐标系）。占用检查与消歧的唯一事实来源。"""

    def __init__(self) -> None:
        self.placed: dict[str, str] = {}  # 方块色(中文) -> 托盘色(中文)
        self.placed_positions: list[tuple[float, float]] = []  # 已放置方块的基坐标 (x, y)
        self.mapped: dict[str, tuple[float, float]] = {}  # 建图缓存："B_红"/"T_黄" -> 平均基坐标
        # 建图框角建档（issue #273）：仅 T_ 槽位（刚性整板）记录，纯旋转移动的触发信号；
        # B_ 块每局随机摆放，角度无建档意义
        self.mapped_frame_angles: dict[str, float] = {}

    def mark_placed(self, block: BlockObject, tray: TrayObject, tray_base: tuple[float, float]) -> None:
        """放置成功后记录。"""
        self.placed[to_zh(block.color)] = to_zh(tray.color)
        self.placed_positions.append(tray_base)

    def mark_occupied(self, block: BlockObject, tray: TrayObject) -> None:
        """只记占用、不记位置：复检 FAILED 的保护语义——目标位不再被后续步骤触碰，
        但不写入 placed_positions（放置位置未知，写入即毒化「就近已放置排除」，
        2026-08-07 连锁失败实锤，issue #273）。"""
        self.placed[to_zh(block.color)] = to_zh(tray.color)

    def is_occupied(self, tray_color: str) -> bool:
        """目标托盘是否已被（自己）放置的方块占用。"""
        return to_zh(tray_color) in self.placed.values()

    def is_near_placed(self, base_xy: tuple[float, float], threshold: float = DISAMBIGUATE_THRESHOLD_M) -> bool:
        """某基坐标是否靠近已放置方块（用于排除同色误检）。"""
        return any((base_xy[0] - px) ** 2 + (base_xy[1] - py) ** 2 < threshold**2 for px, py in self.placed_positions)

    def set_mapped(self, key: str, base_xy: tuple[float, float], *, frame_angle_deg: float | None = None) -> None:
        """写入建图平均位置。key: "B_红"（方块）或 "T_黄"（托盘）。框角建档可选。"""
        self.mapped[key] = base_xy
        if frame_angle_deg is None:
            self.mapped_frame_angles.pop(key, None)
        else:
            self.mapped_frame_angles[key] = frame_angle_deg

    def mapped_xy(self, key: str) -> tuple[float, float] | None:
        return self.mapped.get(key)

    def mapped_frame_angle(self, key: str) -> float | None:
        """建图框角建档值（mod 90 折叠规范角，度）；未建档返回 None。"""
        return self.mapped_frame_angles.get(key)

    def tray_constellation(self) -> dict:
        """T_ 槽位建图先验 → constellation（tray_key 英文键 SlotObservation），板位姿跟随用。"""
        constellation = {}
        for key, xy in self.mapped.items():
            if not key.startswith("T_"):
                continue
            constellation[f"T_{to_en(key.removeprefix('T_'))}"] = SlotObservation(
                x_m=xy[0], y_m=xy[1], frame_angle_deg=self.mapped_frame_angles.get(key)
            )
        return constellation

    def apply_board_transform(self, transform) -> None:
        """板位姿跟随：T_ 先验位置随 M 变换、框角按真实 Δθ 叠加后 mod 90 折叠（ADR 0011）。"""
        for key in [key for key in self.mapped if key.startswith("T_")]:
            new_xy = transform.apply_point(*self.mapped[key])
            angle = self.mapped_frame_angles.get(key)
            self.set_mapped(
                key,
                new_xy,
                frame_angle_deg=None if angle is None else wrap_yaw_deviation_deg(angle + transform.rotation_deg),
            )

    def reset(self) -> None:
        """清空（新一局装配开始前调用）。"""
        self.placed.clear()
        self.placed_positions.clear()
        self.mapped.clear()
        self.mapped_frame_angles.clear()


class VisionService:
    """视觉服务。任务对象只调这里的方法，不关心后端与消歧细节。"""

    def __init__(
        self,
        vm: VmClient,
        backend: DetectBackend,
        world: WorldState,
        logger=None,
        image_presentation: TaskImagePresentationPort | None = None,
    ):
        self._vm = vm  # 共享连接层：拍照 / 探活 / 裸检测（两后端都走 VM TCP）
        self._backend = backend  # 检测接缝：VmDetectAdapter / OpenCVDetectBackend
        self._opencv_backend = backend if isinstance(backend, OpenCVDetectBackend) else None
        self._image_presentation = image_presentation
        self._image_stage: TaskImageStage | None = None
        self._image_stage_paths: list[str] = []
        self._world = world
        self._logger = logger  # AgentLogger | None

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
        return self._vm.is_connected

    def color_calibration_available(self) -> bool:
        """当前实际接线是否支持本地颜色标定。"""
        return self._opencv_backend is not None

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
        """热更新视觉连接参数（透传 VmClient；host/port 变化自动重连一次）。"""
        await self._vm.apply_config(host=host, port=port, timeout=timeout, image_dir=image_dir)

    async def probe(self) -> bool:
        """探活：透传 VmClient（复用业务连接主动往返）。"""
        return await self._vm.probe()

    async def detect_raw(self, color: str):
        """裸检测（调试用）：不做区域包装与消歧，直接返回 VM 的 DetectResult（相机系 mm）。"""
        return await self._vm.detect_objects(color)

    # ─── 拍照 ───

    @logged("vision")
    async def capture_task_card(self) -> str:
        """触发任务卡拍照，返回新图片路径。"""
        image_path = await self._vm.capture_task_card()
        if self._image_presentation is not None and self._image_stage is not None and image_path:
            self._present(
                lambda: self._image_presentation.captured(self._image_stage, image_path, backend="vm", raw_only=True)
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
    async def detect_blocks(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> list[BlockObject]:
        """检测源区指定颜色方块（绝对坐标，米）。waypoint 必填（选标定层 / 路由依据）。"""
        objects = await self._backend.detect(color, waypoint, capture_pose, layer=layer)
        return [self._wrap(obj, BlockObject, color, capture_pose) for obj in objects]

    @logged("vision")
    async def detect_trays(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> list[TrayObject]:
        """检测目标区指定颜色托盘（绝对坐标，米）。

        业务路径（layer 缺省）：按用途文件夹取托盘底板层（issue #159），缺层即
        CalibrationNotReadyError（零跨用途回退）；返回对象的 z = 放置工作高度
        （槽内物块层 anchor_z，同样缺层即报错）。
        显式传层为调试/校核路径：z 维持该检测层 anchor_z，不做放置高度覆写。
        """
        explicit = layer is not None
        purpose = purpose or (None if explicit else PURPOSE_TRAY_FLOOR)
        objects = await self._backend.detect(color, waypoint, capture_pose, layer=layer, purpose=purpose)
        return [self._wrap_tray(obj, color, capture_pose, waypoint, override_z=not explicit) for obj in objects]

    @logged("vision")
    async def detect_blocks_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
    ):
        """OpenCV 检测方块，并返回同次拍照的世界对象、像素检测与图片路径。"""
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose, layer=layer)
        batch.objects = [self._wrap(obj, BlockObject, color, capture_pose) for obj in batch.objects]
        return batch

    @logged("vision")
    async def detect_trays_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
        purpose: str | None = None,
    ):
        """OpenCV 检测托盘，并返回同次拍照的世界对象、像素检测与图片路径。层与 z 语义同 detect_trays。"""
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        explicit = layer is not None
        purpose = purpose or (None if explicit else PURPOSE_TRAY_FLOOR)
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose, layer=layer, purpose=purpose)
        batch.objects = [
            self._wrap_tray(obj, color, capture_pose, waypoint, override_z=not explicit) for obj in batch.objects
        ]
        return batch

    @logged("vision")
    async def detect_blocks_multi(
        self, colors: list[str], capture_pose: RobotPose, *, waypoint: str
    ) -> dict[str, list[BlockObject]]:
        """一次拍照、同帧多色检测源区方块（issue #208 站位外循环建图），返回各色候选。

        OpenCV 后端检测输入是已拍照片，同帧多色天然支持（每站位只拍一张）；
        VM 后端协议限制（裸颜色命令即触发一次拍照，协议 V2.0）无同帧多色能力——
        逐色走 detect_blocks 旧路径，拍照/移动次数与重构前一致（VM 后端行为不变）。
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

        层/z 语义同 detect_trays 业务路径（托盘底板层解算 XY、z 覆写为放置工作高度）；
        VM 后端逐色旧路径说明见 detect_blocks_multi。
        """
        backend = self._opencv_backend
        if backend is None:
            return {color: await self.detect_trays(color, capture_pose, waypoint=waypoint) for color in colors}
        try:
            batches = await backend.detect_colors(colors, waypoint, capture_pose, purpose=PURPOSE_TRAY_FLOOR)
        except Exception:
            self._publish_detection_failure()
            raise
        self._publish_batches(batches)
        return {
            color: [
                self._wrap_tray(obj, color, capture_pose, waypoint, override_z=True) for obj in batches[color].objects
            ]
            for color in colors
        }

    # ─── 高阶：消歧 + 绝对坐标，一步到位 ───

    @logged("vision")
    async def find_block(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> BlockObject | None:
        """找到源区目标方块（已排除已放置同色物体的误检）。找不到返回 None。"""
        result = await self.find_block_detailed(color, capture_pose, waypoint=waypoint, layer=layer)
        return result.selected

    @logged("vision")
    async def find_tray(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> TrayObject | None:
        """找到真正的托盘色块（已排除已放置同色方块的误检）。找不到返回 None。"""
        result = await self.find_tray_detailed(color, capture_pose, waypoint=waypoint, layer=layer, purpose=purpose)
        return result.selected

    @logged("vision")
    async def find_block_detailed(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> VisionSelectionResult:
        """定位方块并返回与正式业务完全同源的候选选择证据。"""
        return await self._find_detailed(
            color,
            capture_pose,
            waypoint=waypoint,
            layer=layer,
            object_kind="block",
            hint_key=f"B_{to_zh(color)}",
        )

    @logged("vision")
    async def find_tray_detailed(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
        purpose: str | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        """定位托盘并返回同色排除距离、原因与最终选择。

        exclude_near（issue #310）：调用方额外排除点（如补偿会话的会话内已放置
        落点），与世界状态的已放置位置走同一条 20mm 就近排除——排除算法全系统
        仅此一份，状态各归各。
        """
        return await self._find_detailed(
            color,
            capture_pose,
            waypoint=waypoint,
            layer=layer,
            purpose=purpose,
            object_kind="tray",
            hint_key=f"T_{to_zh(color)}",
            exclude_near=exclude_near,
        )

    @logged("vision")
    async def confirm_placed(
        self,
        tray_color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
        purpose: str | None = None,
        block_color: str | None = None,
        expected_xy: tuple[float, float] | None = None,
    ) -> bool:
        """放置后复测。

        OpenCV 后端且给出块色与预期槽位（issue #273 复检升级）：走落槽测量
        （issue #310，与补偿学习共用）——在槽位容差内 = 成功；检出但在别处 =
        误放失败（位置真相，不重试）；未检出 = 双帧复核皆空才判失败。
        否则维持旧口径：T_ 色块被遮挡/消失 = 放置成功；仍清晰可见 = 疑似未放上。
        空检出双帧确认（issue #193）：放置确认与托盘检测共用的检测器并不稳健，
        单帧漏检会把"放置失败"误判为成功（带块上移/空中掉落场景的复检盲区）。
        """
        if self._opencv_backend is not None and block_color is not None and expected_xy is not None:
            measurement = await self.measure_placement(
                block_color, capture_pose, waypoint=waypoint, expected_xy=expected_xy
            )
            return measurement.failure is None
        tray = await self.find_tray(tray_color, capture_pose, waypoint=waypoint, layer=layer, purpose=purpose)
        if tray is not None:
            return False
        retry = await self.find_tray(tray_color, capture_pose, waypoint=waypoint, layer=layer, purpose=purpose)
        return retry is None

    @logged("vision")
    async def measure_placement(
        self, block_color: str, capture_pose: RobotPose, *, waypoint: str, expected_xy: tuple[float, float]
    ) -> PlacementMeasurement:
        """落槽测量（块顶层用途；统一双帧复核，issue #193/#310）。

        生产放置确认与补偿学习共用的唯一落槽语义：同色块一局仅一块，
        最近点 + 槽位容差即结论。OpenCV 专属能力（调用方前置校验后端）。
        展示发布走既有 stage 机制：生产 stage 内发证据帧；补偿会话无 stage
        天然不推首页展示（#294 契约不变）。
        """
        backend = self._opencv_backend
        if backend is None:
            raise RuntimeError("落槽测量需要 OpenCV 后端（VM 后端无块顶层用途层）")
        last_image_path: str | None = None
        for _ in range(2):
            try:
                batches = await backend.detect_colors(
                    [block_color], waypoint, capture_pose, purpose=PURPOSE_TRAY_BLOCK_TOP
                )
            except Exception:
                self._publish_detection_failure()
                raise
            self._publish_batches(batches)
            batch = batches[block_color]
            last_image_path = batch.image_path
            objects = batch.objects
            if not objects:
                continue  # 空检出：重拍一帧复核（单帧漏检不误判）
            nearest = min(objects, key=lambda obj: hypot(obj.x - expected_xy[0], obj.y - expected_xy[1]))
            distance = hypot(nearest.x - expected_xy[0], nearest.y - expected_xy[1])
            failure = None if distance <= _CONFIRM_SLOT_TOLERANCE_M else "out_of_tolerance"
            return PlacementMeasurement(
                measured=nearest, distance_m=distance, image_path=batch.image_path, failure=failure
            )
        return PlacementMeasurement(measured=None, distance_m=None, image_path=last_image_path, failure="not_detected")

    # ─── 标定热更新（九点标定完成/删层/切默认后由路由调用） ───

    def reload_calibration(self, waypoint: str) -> None:
        """热更新指定观察位的标定层（透传后端；VM 后端空实现）。"""
        self._backend.reload(waypoint)

    def remove_calibration(self, waypoint: str) -> None:
        """移除指定观察位的全部标定层（透传后端；VM 后端空实现）。"""
        self._backend.remove(waypoint)

    # ─── 内部 ───

    @staticmethod
    def _wrap(obj: VisionObject, cls, color: str, capture_pose: RobotPose):
        """绝对坐标包装为业务对象（带颜色与拍照位姿）。"""
        return cls(x=obj.x, y=obj.y, z=obj.z, angle=obj.angle, color=to_zh(color), capture_pose=capture_pose)

    def _wrap_tray(
        self, obj: VisionObject, color: str, capture_pose: RobotPose, waypoint: str, *, override_z: bool
    ) -> TrayObject:
        """托盘包装：业务路径（override_z）把 z 覆写为放置工作高度（issue #159）。

        托盘 XY 在底板层解算，但 place 的 press 基准必须是槽内物块层顶面——不能沿用
        检测层 z：检测层是底板层时那是槽底高度，会压到槽底以下把物块怼进托盘。
        槽内物块层缺失时显式报错（零跨用途回退，#125 撞机教训）；VM 后端无层概念不覆写。
        显式传层的调试/校核路径（override_z=False）不覆写。
        """
        wrapped = self._wrap(obj, TrayObject, color, capture_pose)
        if override_z and self._opencv_backend is not None:
            place_z = self._place_anchor_z(waypoint)
            if place_z is None:
                raise CalibrationNotReadyError("uncalibrated", waypoint, purpose=PURPOSE_TRAY_BLOCK_TOP)
            wrapped.z = place_z
        return wrapped

    def _place_anchor_z(self, waypoint: str) -> float | None:
        """放置工作高度（槽内物块层文件夹默认层 anchor_z，缺失返回 None）；VM 后端返回 None。"""
        backend = self._opencv_backend
        return backend.place_anchor_z(waypoint) if backend is not None else None

    def _disambiguate(self, objects: list, hint_key: str | None = None):
        """同色消歧（基坐标系）：排除已放置位置附近的物体；
        仍有多个候选且有建图提示时，取离建图位置最近的。"""
        return self._select(objects, hint_key=hint_key).selected

    async def _find_detailed(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None,
        object_kind: str,
        hint_key: str,
        purpose: str | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        if self._opencv_backend is None:
            if object_kind == "block":
                objects = await self.detect_blocks(color, capture_pose, waypoint=waypoint, layer=layer)
            else:
                objects = await self.detect_trays(color, capture_pose, waypoint=waypoint, layer=layer, purpose=purpose)
            return self._select(objects, hint_key=hint_key, exclude_near=exclude_near)

        try:
            if object_kind == "block":
                batch = await self.detect_blocks_with_evidence(color, capture_pose, waypoint=waypoint, layer=layer)
            else:
                batch = await self.detect_trays_with_evidence(
                    color, capture_pose, waypoint=waypoint, layer=layer, purpose=purpose
                )
        except Exception:
            self._publish_detection_failure()
            raise
        result = self._select(batch.objects, hint_key=hint_key, pixels=batch.detections, exclude_near=exclude_near)
        result.image_path = batch.image_path
        result.layer = getattr(batch, "layer", layer)
        result.purpose = getattr(batch, "purpose", purpose)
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
        hint_key: str | None = None,
        pixels: list[dict] | None = None,
        exclude_near: list[tuple[float, float]] | None = None,
    ) -> VisionSelectionResult:
        candidates = [
            SelectionCandidate(index=index, obj=obj, pixel=pixels[index] if pixels and index < len(pixels) else None)
            for index, obj in enumerate(objects)
        ]
        if not candidates:
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")

        # 就近排除：世界状态已放置位置 + 调用方额外排除点（issue #310），同一阈值同一规则
        exclusion_points = [*self._world.placed_positions, *(exclude_near or ())]
        for candidate in candidates:
            base_xy = self._base_xy(candidate.obj)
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

        hint = self._world.mapped_xy(hint_key) if hint_key else None
        if len(available) > 1 and hint is not None:
            for candidate in available:
                base_xy = self._base_xy(candidate.obj)
                candidate.distance_to_hint_m = hypot(base_xy[0] - hint[0], base_xy[1] - hint[1])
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

    @staticmethod
    def _base_xy(obj: VisionObject) -> tuple[float, float]:
        """物体基坐标 (x_m, y_m)：适配器已输出绝对坐标米。"""
        return (obj.x, obj.y)

    def base_position(self, obj: VisionObject) -> tuple[float, float]:
        """公开：物体基坐标（WorldState.mark_placed 用）。"""
        return self._base_xy(obj)
