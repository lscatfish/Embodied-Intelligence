# SPDX-License-Identifier: Apache-2.0
"""OpenCVDetectBackend：组合 detector + 全局相机模型快照 + 可插拔采图源。

解算内核（issue #590）：全局相机模型一次标定、全场共用——每个检测到的
30mm 色块从当帧照片自带 Z（尺寸先验估高，方块/已放块），槽检测用存档
槽底平面（精度主战场，存档值比逐帧估计稳）；像素先去畸变再进模型。
拍照位姿守卫只剩朝向闸（≤1°，ADR 0014 观测 RZ 锁定）：高度与 XY 平移
由模型按「拍照位姿 − 标定基准位姿」修正精确吸收，ΔZ 5mm 旧闸已删除。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from math import hypot

import cv2

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.camera.store import (
    CameraModelStore,
    PlaneArchives,
    StoredCameraModel,
    effective_camera_model,
)
from embodied_agent.vision.capture import FrameSource
from embodied_agent.vision.image_selector import latest_capture_image
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.opencv.detector import ColorDetector
from embodied_agent.vision.opencv.touch_estimate import estimate_touch_zs
from embodied_agent.vision.surface_geometry import GeometryChangedError, ObservationSurface, TaskGeometry
from robot_protocol.block_specs import block_edge_m
from robot_protocol.colors import to_en
from robot_protocol.pose import RobotPose, quaternion_angle_deg

# 平面语义（#590）：None = 逐检测估高（方块类）；slot_floor = 槽底存档平面；
# slot_block_top = 落槽块顶已知平面（槽底存档 + 块高，2026-09-25 红块事故——
# 估高失真经偏轴视差漏进 xy，物理已知平面不再吃掩码面积亏蚀）
PLANE_SLOT_FLOOR = "slot_floor"
PLANE_SLOT_BLOCK_TOP = "slot_block_top"

# 朝向闸（度）：整套线性模型的前提是「拍照朝向 = 标定朝向」（ADR 0014
# 观测 RZ 锁定），超限说明示教点被改/走错点位/臂故障——宁可停不猜
_ORIENTATION_LIMIT_DEG = 1.0

# 默认阈值受控回退的候选半径（issue #1891）：放置成功时块贴着期望位（现场实测
# 偏差 0.5~1.5mm），20mm 与复检中心门同级（2026-09-27 起同为 20mm），容得下
# 轻微放置散布，又远小于托盘间距（≥60mm），位置先验防默认域串色全靠这道门。
# 世界系方形门的 aspect 下限（#1890 棕块实证：剥须真角点解算 aspect 0.975）：
# 段 2 的真正判据——透视梯形在世界系还原正方形，粘连/毁形超界即拒。
_WORLD_SQUARE_ASPECT_MIN = 0.90


class CalibrationNotReadyError(RuntimeError):
    """全局相机模型未就绪。reason 机器可读（"uncalibrated"），路由层据此给引导文案。"""

    def __init__(self, reason: str = "uncalibrated"):
        self.reason = reason
        super().__init__("全局相机模型未标定，请先在九点标定页完成多高度标定（锚定 + 多档扫点）")


class PlaneNotCalibratedError(RuntimeError):
    """相机模型已发布但平面存档未标定（模块 1 完成、模块 2 未做，issue #649）：槽检测需槽底平面。

    不静默用错平面——GUI 可见明确业务错误，引导到标定页「平面标定」卡完成模块 2。
    """

    def __init__(self):
        super().__init__("平面未标定，请先完成平面标定（标定页「平面标定」卡）")


class ObservationPoseMismatchError(RuntimeError):
    """拍照法兰朝向与标定朝向差超出容差（高度/平移已被模型精确吸收，不设闸）。"""

    def __init__(self, *, rotation_deg: float):
        self.rotation_deg = rotation_deg
        super().__init__(f"拍照朝向与标定朝向差 {rotation_deg:.2f}°（限 {_ORIENTATION_LIMIT_DEG}°）")


@dataclass
class OpenCVDetectionBatch:
    """同一次 CAPTURE 的世界坐标对象、像素检测结果和原图路径。"""

    objects: list[VisionObject]
    detections: list[dict]
    image_path: str
    plane: str | None = None  # 解算平面语义（None=逐检测估高，slot_floor=槽底存档）
    color_profile: str | None = None
    calibration_pose: RobotPose | None = None
    capture_pose: RobotPose | None = None
    displacement_xy_m: tuple[float, float] = (0.0, 0.0)


class OpenCVDetectBackend:
    """OpenCV 检测后端。经 FrameSource 拍照，本地完成检测与坐标解算。"""

    def __init__(
        self,
        store: CameraModelStore,
        stored: StoredCameraModel | None = None,
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        frame_source: FrameSource | None = None,
        color_profiles: ColorProfileStore | None = None,
        detection: DetectionService | None = None,
        capture_observer=None,
        block_edge_mm: float = 30.0,
        distortion_apply: bool = True,
    ):
        # store 一律注入（issue #401 实例归一）：生产为组合根唯一实例，
        # 热更新由 store 订阅机制在组合根驱动。
        self._store = store
        self._stored = stored
        self._image_dir = image_dir
        self._frame_source = frame_source
        # 像素级检测统一委托 DetectionService（issue #94：策略显式化）。
        # 未注入时按 detector/color_profiles 参数现场组合（测试与独立用法保持兼容）。
        self._detection = detection or DetectionService(detector=detector, color_profiles=color_profiles)
        self._capture_observer = capture_observer
        # 面积估高按色取 block_specs.block_edge_m（总评审修复）；本字段降级为
        # 九色词汇外未知颜色的兜底初值（旧路径配置单值语义保留）
        self._block_edge_mm = float(block_edge_mm)
        # 运行时畸变开关（issue #670 期 1）：构造期捕获，仅 .env 重启生效；
        # 关闭时加载的模型为 effective_camera_model 零畸变等效视图
        self._distortion_apply = bool(distortion_apply)

    def set_capture_observer(self, observer) -> None:
        """设置已有 CAPTURE 完成后的展示观察者。"""
        self._capture_observer = observer

    @property
    def color_profiles(self) -> ColorProfileStore:
        """颜色档案存储（检测服务持有的共享实例，标定页写盘与本后端检测缓存天然一致）。"""
        return self._detection.color_profiles

    @property
    def detection(self) -> DetectionService:
        """像素检测服务（原位检查等图像分析共用同一实例与颜色档案，issue #1813）。"""
        return self._detection

    @property
    def has_model(self) -> bool:
        """是否已加载全局相机模型（启动日志用）。"""
        return self._stored is not None

    @classmethod
    def load_all(
        cls,
        store: CameraModelStore,
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        frame_source: FrameSource | None = None,
        color_profiles: ColorProfileStore | None = None,
        detection: DetectionService | None = None,
        block_edge_mm: float = 30.0,
        distortion_apply: bool = True,
    ) -> OpenCVDetectBackend:
        """加载全局相机模型快照（cli 启动与热更新共用同一套加载逻辑）。

        distortion_apply（issue #670 期 1）：运行时畸变开关，关闭时经
        effective_camera_model 加载零畸变等效视图（构造期捕获，仅 .env 重启生效）。
        """
        return cls(
            store,
            stored=effective_camera_model(store.load(), distortion_apply=distortion_apply),
            image_dir=image_dir,
            detector=detector,
            frame_source=frame_source,
            color_profiles=color_profiles,
            detection=detection,
            block_edge_mm=block_edge_mm,
            distortion_apply=distortion_apply,
        )

    def reload(self) -> None:
        """热更新：重新加载全局相机模型（标定完成/删除后由 store 订阅调用）。"""
        self._stored = effective_camera_model(self._store.load(), distortion_apply=self._distortion_apply)

    def remove(self) -> None:
        """模型整体失效（store 删除事件后调用）。颜色档案不受影响。"""
        self._stored = None

    async def detect(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        plane: str | None = None,
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标 VisionObject 列表（x/y/z 米，angle 度，世界系）。

        plane: 解算平面语义（#590）——None = 逐检测估高（方块顶面/已放块顶面，
        z 为该检测当帧估出的接触高度）；PLANE_SLOT_FLOOR = 槽底存档平面（找槽）；
        PLANE_SLOT_BLOCK_TOP = 落槽块顶已知平面（槽底存档 + 块高，落槽复检专用——
        掩码面积亏蚀不再经视差漏进 xy，2026-09-25 红块事故）。
        capture_pose: 拍照位姿（模型按其相对标定基准修正，XY/高度平移精确吸收）。
        拍照统一经注入的 FrameSource；独立回放未注入时取目录最新图。
        """
        batch = await self.detect_with_evidence(color, waypoint, capture_pose, plane=plane)
        return batch.objects

    async def detect_with_evidence(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        plane: str | None = None,
    ) -> OpenCVDetectionBatch:
        """检测并保留同一次 CAPTURE 的像素结果和图片路径，供权威校核接口展示。"""
        model, archives = self._resolve_model()
        validate_observation_pose(model, capture_pose)
        path = await self._capture_once()
        return await self._detect_from_image(model, archives, path, color, waypoint, capture_pose, plane)

    async def detect_colors(
        self,
        colors: list[str],
        waypoint: str,
        capture_pose: RobotPose,
        *,
        plane: str | None = None,
    ) -> dict[str, OpenCVDetectionBatch]:
        """一次拍照、同帧多色检测（issue #208 站位外循环建图）：每站位只 CAPTURE 一次。

        检测输入是已拍照片，一次 imread + 一次多色检测共享预处理（issue #1028：
        复用 detect_all，多色不再逐色重复解码/预处理），各色结果与逐色
        detect_with_evidence 等价（场景静态，同站位照片内容一致）。
        """
        model, archives = self._resolve_model()
        validate_observation_pose(model, capture_pose)
        path = await self._capture_once()
        detections_by_color = await asyncio.to_thread(self.detect_multi_sync, path, colors, waypoint)
        return {
            color: await self._solve_detections(
                model, archives, path, color, waypoint, capture_pose, plane, detections_by_color[color][0]
            )
            for color in colors
        }

    async def _capture_once(self) -> str:
        """CAPTURE 一次并返回本次拍照的新图路径；未等到新图抛 FileNotFoundError。

        消费 capture_task_card 的返回值而非再次 glob：超时兜底返回空串时
        （回执成功 ≠ 落盘），不再静默取目录里上一张旧图——失败沿既有链路
        浮出（与 _latest_image 目录空抛 FileNotFoundError 同风格）。
        """
        if self._frame_source is not None:
            path = await self._frame_source.capture()
            if not path:
                raise FileNotFoundError("拍照后未等到新图片")
        else:
            path = self._latest_image()
        if self._capture_observer is not None:
            self._capture_observer(path)
        return path

    async def _detect_from_image(
        self,
        model: GlobalCameraModel,
        archives: PlaneArchives | None,
        path: str,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        plane: str | None,
    ) -> OpenCVDetectionBatch:
        """对已有图像做单色检测 + 逐检测解算（不触发拍照）。

        每个检测先定平面高度（估高或存档），再用该平面把中心像素与角点
        换算为世界坐标——z 即该检测目标面的接触高度（语义沿用旧 anchor_z：
        杯尖触到该平面时的法兰 Z）。
        """
        detections = await asyncio.to_thread(self.detect_sync, path, color, waypoint)
        return await self._solve_detections(model, archives, path, color, waypoint, capture_pose, plane, detections)

    async def _solve_detections(
        self,
        model: GlobalCameraModel,
        archives: PlaneArchives | None,
        path: str,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        plane: str | None,
        detections: list[dict],
    ) -> OpenCVDetectionBatch:
        """逐检测解算（估高 / transform / #673 对齐过滤）；单色与多色路径共用。

        detections 已由检测阶段产出（单色 detect_sync 或一次 imread 的多色
        detect_multi_sync），本链只做与颜色相关的解算，不重复解码/预处理。
        """
        # 存档缺省（模块 1 已发布、模块 2 未标定的窗口期）：已知平面类解算明确业务
        # 错误，不静默用错平面——空检帧同样拒绝（不能只按「有检出才拦」）
        if plane in (PLANE_SLOT_FLOOR, PLANE_SLOT_BLOCK_TOP) and archives is None:
            raise PlaneNotCalibratedError()

        # 逐检测平面接触高度：槽底/落槽块顶存档平面恒定；估高路径走共享原语
        # estimate_touch_zs（面积口径 #639），估高越界（None）的检测跳过、不中止整帧。
        if plane == PLANE_SLOT_FLOOR:
            plane_touch_zs: list[float | None] = [archives.slot_floor_touch_z] * len(detections)
        elif plane == PLANE_SLOT_BLOCK_TOP:
            height = self.block_height_m()
            if height is None:
                raise PlaneNotCalibratedError()  # 台面缺档 → 块高不可解：显式报错不猜平面
            plane_touch_zs = [archives.slot_floor_touch_z + height] * len(detections)
        else:
            # 面积估高按色取顶面边长（总评审修复：block_edge_m 九色单点的第四消费方）——
            # 青/粉/棕 28mm 源块若沿用 30mm 口径估高会系统性偏高约 7%，抓取 z 随之偏移。
            # 九色词汇外的未知颜色回退构造期 block_edge_mm 兜底初值，保持旧降级路径语义
            # （VM 后端/未标定的校准交叉校验仍是面积口径估算，正式任务走 C 表面解算）。
            try:
                size_mm = block_edge_m(to_en(color)) * 1000.0
            except ValueError:
                size_mm = self._block_edge_mm
            plane_touch_zs = await estimate_touch_zs(model, detections, capture_pose, size_mm)
        return self._solve_batch(model, path, color, waypoint, capture_pose, plane, plane_touch_zs, detections)

    def _solve_batch(
        self,
        model: GlobalCameraModel,
        path: str,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        plane: str | None,
        plane_touch_zs: list[float | None],
        detections: list[dict],
    ) -> OpenCVDetectionBatch:
        """像素检测 → 世界对象解算循环（一切解算路径的唯一实现，issue #1813 抽取）。

        plane_touch_zs 与 detections 一一对应（None 跳过该检测）；接触高度来源
        语义（估高 / 存档平面 / 任务几何表面）由调用方决定，本循环只负责
        「逐检测按给定接触高度投影中心与角点 + 组装证据批次」。
        """
        profile = self.color_profiles.profile_for(waypoint, to_en(color))

        results = []
        # 像素检测与解算对象一一对齐（issue #673）：估高越界被跳过的检测不同时
        # 保留其像素 dict——batch.detections[i] 恒为 batch.objects[i] 的同源检测
        # （消费方已按此不变量做 strict zip，如 gui 权威校核接口）
        kept_detections = []
        for det, plane_touch_z in zip(detections, plane_touch_zs):
            if plane_touch_z is None:
                continue
            corners = [(float(px[0]), float(px[1])) for px in det["corners_px"]]
            x_mm, y_mm = model.transform(
                det["center_u"], det["center_v"], capture_pose=capture_pose, plane_touch_z=plane_touch_z
            )
            angle_deg = model.transform_angle(corners, capture_pose=capture_pose, plane_touch_z=plane_touch_z)
            results.append(
                VisionObject(
                    x=x_mm / 1000.0,
                    y=y_mm / 1000.0,
                    z=plane_touch_z,
                    angle=angle_deg,
                    capture_pose=capture_pose,
                )
            )
            kept_detections.append(det)
        reference_pose = model.reference_pose
        return OpenCVDetectionBatch(
            objects=results,
            detections=kept_detections,
            image_path=path,
            plane=plane,
            color_profile="calibrated" if profile is not None else "default",
            calibration_pose=reference_pose,
            capture_pose=capture_pose,
            displacement_xy_m=(capture_pose.x - reference_pose.x, capture_pose.y - reference_pose.y),
        )

    async def detect_on_surface(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        geometry: TaskGeometry,
        surface: ObservationSurface,
    ) -> OpenCVDetectionBatch:
        """等高任务几何表面检测（issue #1813 工包 C）：按冻结快照解算，替代逐检测估高。

        接触高度 = geometry.contact_z(surface)（已知支撑面定位，正式任务不再走
        30mm 面积估高）；像素投影用 geometry.model——与 _solve_detections 现行
        取用链同源（均取自 stored 快照的等效视图），同 geometry 内自洽。

        指纹闸两道：入口比对当前快照指纹，曝光（CAPTURE 返回）后复核——中途
        标定换版（重标/平面重写触发热更新）即弃帧抛 GeometryChangedError，
        绝不发布跨模型版本混合解算的有效定位。实际 capture_pose 与 image_path
        随结果保留。
        """
        self._guard_geometry(geometry)
        validate_observation_pose(geometry.model, capture_pose)
        path = await self._capture_once()
        self._guard_geometry(geometry)
        detections = await asyncio.to_thread(self.detect_sync, path, color, waypoint)
        contact_z = geometry.contact_z(surface)
        return self._solve_batch(
            geometry.model,
            path,
            color,
            waypoint,
            capture_pose,
            surface.value,
            [contact_z] * len(detections),
            detections,
        )

    async def detect_placement_default_prior(
        self,
        block_color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        plane_touch_z: float | None,
        image_path: str,
    ) -> OpenCVDetectionBatch | None:
        """落槽测量空检出的受控回退（2026-09-27 复检默认范围再认）。

        与 detect_on_surface_default_prior 同构（surface 版两段，本版单段）：
        DEFAULT_ONLY 同帧复检，**全帧唯一候选才采纳**（防同色串色——2026-09-27
        紫块事故族的防护门）；远处候选不否决，由下游位置门如实判。无候选/
        多候选返回 None，调用方维持 not_detected 语义。不重新拍照：复用失败
        批次的 image_path，同帧同位姿、按落槽块顶已知平面解算。
        """
        model, archives = self._resolve_model()
        validate_observation_pose(model, capture_pose)
        detections = await asyncio.to_thread(
            self.detect_sync, image_path, block_color, waypoint, policy=SearchPolicy.DEFAULT_ONLY
        )
        if len(detections) != 1 or plane_touch_z is None:
            return None
        batch = self._solve_detections(
            model, archives, image_path, block_color, waypoint, capture_pose, "PLANE_SLOT_BLOCK_TOP", detections
        )
        batch.color_profile = "default_prior"
        return batch

    async def detect_on_surface_default_prior(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        geometry: TaskGeometry,
        surface: ObservationSurface,
        image_path: str,
    ) -> OpenCVDetectionBatch | None:
        """档案链空检出时的受控回退（issue #1891/#1890），两段都在同一帧上：

        - 段 1（default_prior）：DEFAULT_ONLY 复检——救「H/S 漂出档案窗但仍在
          默认域内」的块（22:08 青块，距期望 1.5mm 实证）。
        - 段 2（profile_prior）：档案严格范围 + 剥须真角点 + **世界系方形门**——
          救「透视梯形 + 细须毁形」的块（#1890 棕块实证：真角点解算回 30.1~30.9mm
          正方形；判据是物理尺寸：四边 ∈ 块边长 ±15% 且世界 aspect ≥0.90，
          长条/粘连超界即拒）。

        采纳门 = **唯一性**（全帧恰一个候选，防同色串色，区别于 issue #182 禁止的
        无条件全面回退）；ADR 0030-4 所见优先——先验位置不作否决，原
        「expected±20mm」采纳门废止：远处候选采纳后由下游位置门如实判
        position_out_of_tolerance（记 failed 不停机），不再被先验隐匿。
        无合格候选返回 None，调用方维持原 not_detected 语义。不重新拍照：
        复用失败批次的 image_path，同帧同位姿、按同一表面接触高度解算。
        """
        self._guard_geometry(geometry)
        contact_z = geometry.contact_z(surface)

        def solve(detections: list[dict]) -> OpenCVDetectionBatch:
            return self._solve_batch(
                geometry.model,
                image_path,
                color,
                waypoint,
                capture_pose,
                surface.value,
                [contact_z] * len(detections),
                detections,
            )

        def accept(batch: OpenCVDetectionBatch, marker: str) -> OpenCVDetectionBatch | None:
            if len(batch.objects) != 1:
                return None  # 唯一性门（ADR 0030-4：先验位置不再否决，唯一性防串色保留）
            batch.color_profile = marker
            return batch

        # 段 1：默认阈值复检
        detections = await asyncio.to_thread(
            self.detect_sync, image_path, color, waypoint, policy=SearchPolicy.DEFAULT_ONLY
        )
        if detections:
            accepted = accept(solve(detections), "default_prior")
            if accepted is not None:
                return accepted

        # 段 2：档案范围位置先验检测（世界系方形门）——#1890 棕块实证：透视梯形 +
        # 细须毁形，剥须真角点解算回 30.1~30.9mm 正方形；判据是物理尺寸而非像素形状
        prior_detections = await asyncio.to_thread(self._detect_prior_sync, image_path, color, waypoint)
        if prior_detections:
            prior_batch = solve(prior_detections)
            try:
                edge_mm = block_edge_m(to_en(color)) * 1000.0
            except ValueError:
                edge_mm = self._block_edge_mm
            kept = []
            for index, obj in enumerate(prior_batch.objects):
                corners_px = [(float(px[0]), float(px[1])) for px in prior_batch.detections[index]["corners_px"]]
                world = geometry.model.transform_points(corners_px, capture_pose=capture_pose, plane_touch_z=contact_z)
                edges = [
                    hypot(world[(i + 1) % 4][0] - world[i][0], world[(i + 1) % 4][1] - world[i][1]) for i in range(4)
                ]
                if not (edge_mm * 0.85 <= min(edges) and max(edges) <= edge_mm * 1.15):
                    continue
                if min(edges) / max(edges) < _WORLD_SQUARE_ASPECT_MIN:
                    continue
                kept.append(index)
            if kept:
                accepted = accept(
                    OpenCVDetectionBatch(
                        objects=[prior_batch.objects[i] for i in kept],
                        detections=[prior_batch.detections[i] for i in kept],
                        image_path=prior_batch.image_path,
                        plane=prior_batch.plane,
                        color_profile=prior_batch.color_profile,
                        calibration_pose=prior_batch.calibration_pose,
                        capture_pose=prior_batch.capture_pose,
                        displacement_xy_m=prior_batch.displacement_xy_m,
                    ),
                    "profile_prior",
                )
                if accepted is not None:
                    return accepted
        return None

    def _detect_prior_sync(self, path: str, color: str, waypoint: str) -> list[dict]:
        """段 2 像素检测（to_thread 执行）：imread + 位置先验检测。"""
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        detections, _ = self._detection.detect_prior(image, color, waypoint)
        return detections

    async def detect_colors_on_surface(
        self,
        colors: list[str],
        waypoint: str,
        capture_pose: RobotPose,
        *,
        geometry: TaskGeometry,
        surface: ObservationSurface,
    ) -> dict[str, OpenCVDetectionBatch]:
        """一次拍照、同帧多色、按任务几何固定接触高度解算（板观测块锚点用，issue #1813）。

        与 detect_on_surface 同指纹闸与解算平面；多色共享一次 imread/预处理
        （detect_multi_sync），各色结果与逐色表面检测等价（场景静态）。
        """
        self._guard_geometry(geometry)
        validate_observation_pose(geometry.model, capture_pose)
        path = await self._capture_once()
        self._guard_geometry(geometry)
        detections_by_color = await asyncio.to_thread(self.detect_multi_sync, path, colors, waypoint)
        contact_z = geometry.contact_z(surface)
        return {
            color: self._solve_batch(
                geometry.model,
                path,
                color,
                waypoint,
                capture_pose,
                surface.value,
                [contact_z] * len(detections_by_color[color][0]),
                detections_by_color[color][0],
            )
            for color in colors
        }

    def _guard_geometry(self, geometry: TaskGeometry) -> None:
        """任务几何指纹闸（issue #1813）：当前快照指纹与冻结几何不符（或模型已移除）即失效。"""
        stored = self._stored
        current = None if stored is None else stored.fingerprint
        if current is None or current != geometry.fingerprint:
            raise GeometryChangedError(
                "任务几何快照已失效（相机模型或平面存档已换版），请重新 geometry_snapshot() 冻结"
            )

    # ─── 平面存档与指纹（放置链/指纹绑定消费） ───

    def stored_model(self) -> StoredCameraModel | None:
        """当前模型快照（误差测量等工具与检测共用同一快照）；未标定返回 None。"""
        return self._stored

    def plane_archives(self) -> PlaneArchives | None:
        """平面存档（槽底/台面接触高度）；模型未加载返回 None。"""
        return self._stored.plane_archives if self._stored is not None else None

    def slot_floor_touch_z(self) -> float | None:
        """槽底接触高度（找槽解算与放置深度基准）；未标定返回 None。"""
        archives = self.plane_archives()
        return archives.slot_floor_touch_z if archives is not None else None

    def slot_block_top_touch_z(self) -> float | None:
        """落槽块顶接触高度（槽底存档 + 块高；复检已知平面与归中平面共用）。

        任一存档缺省返回 None——调用方以 None 降级回逐检测估高（模块 2 未标定
        窗口期能力边界，与 CenteredMeasurement 双拍前提同口径）。
        """
        archives = self.plane_archives()
        height = self.block_height_m()
        if archives is None or archives.slot_floor_touch_z is None or height is None:
            return None
        return archives.slot_floor_touch_z + height

    def table_plane_touch_z(self) -> float | None:
        """源区台面接触高度（块高 = 块顶检测 Z − 台面）；未标定返回 None。"""
        archives = self.plane_archives()
        return archives.table_touch_z if archives is not None else None

    def block_height_m(self) -> float | None:
        """块高 = anchor 块顶触摸 − 台面触摸（全触摸链差分，issue #660；锚定台面
        口径 2026-09-25——标定块摆在工作台台面上，托盘滑动不入锚定链）。

        运行期抓放指令 z 的唯一块高读取点（装配步/补偿会话共用）；未标定返回 None。
        """
        if self._stored is None:
            return None
        archives = self._stored.plane_archives
        if archives is None or archives.table_touch_z is None:
            return None
        return self._stored.model.anchor_touch_z - archives.table_touch_z

    def fingerprint(self) -> str | None:
        """当前模型指纹（放置校正样本/补偿经验绑定用）；未标定返回 None。"""
        return self._stored.fingerprint if self._stored is not None else None

    def _resolve_model(self) -> tuple[GlobalCameraModel, PlaneArchives | None]:
        """解析模型与平面存档快照；未标定抛 CalibrationNotReadyError。"""
        stored = self._stored
        if stored is None:
            raise CalibrationNotReadyError("uncalibrated")
        return stored.model, stored.plane_archives

    def find_candidates(self, image, waypoint: str | None = None) -> list[dict]:
        """颜色标定页用：全 6 色扫描汇总候选色块（委托 DetectionService，策略=档案∪默认并集）。"""
        return self._detection.find_candidates(image, waypoint)

    def detect_sync(
        self, path: str, color: str, waypoint: str | None = None, *, policy: SearchPolicy | None = None
    ) -> list[dict]:
        """同步检测（在 to_thread 中执行，不阻塞事件循环）。waypoint 有颜色档案时按档案过滤。

        policy：显式搜索策略覆盖（受控回退传 DEFAULT_ONLY，issue #1891）；缺省维持
        PROFILE_THEN_DEFAULT 工作检测语义。
        """
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        # 工作检测策略=仅档案（无档案回退默认阈值）
        detections, _ = self._detection.detect(
            image, color, waypoint, policy=policy or SearchPolicy.PROFILE_THEN_DEFAULT
        )
        return detections

    def detect_multi_sync(
        self, path: str, colors: list[str], waypoint: str | None = None
    ) -> dict[str, tuple[list[dict], str]]:
        """同步多色检测（在 to_thread 中执行，不阻塞事件循环）：一次 imread，多色共享预处理。

        waypoint 有颜色档案时按档案过滤。返回 {颜色: (检出列表, 档案状态)}
        （issue #1028：detect_colors 一次拍照多色走此入口，不再逐色 imread）。
        """
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        return self._detection.detect_multi(image, colors, waypoint)

    def _latest_image(self) -> str:
        """取最新 00_*.jpeg / 00_*.jpg（按文件名倒序 = 时间戳倒序）。

        无图抛 FileNotFoundError（终止语义：检测前无图 = 检测无从进行，该抛就抛），
        选择器本体为 vision.image_selector 唯一实现。
        """
        latest = latest_capture_image(self._image_dir)
        if latest is None:
            raise FileNotFoundError(f"图像目录为空: {self._image_dir}")
        return str(latest)


def validate_observation_pose(model: GlobalCameraModel, capture_pose: RobotPose) -> None:
    """拍照朝向守卫（ADR 0014 观测 RZ 锁定）：相对标定基准旋转 >1° 拒绝解算。

    单一公开实现——backend 内部检测入口与标定会话（plane/session 等）共用的姿态守卫，
    跨模块不触达私有 API（issue #649 评审 J2）。
    """
    rotation_deg = quaternion_angle_deg(capture_pose.quaternion, model.reference_pose.quaternion)
    if rotation_deg > _ORIENTATION_LIMIT_DEG + 1e-9:
        raise ObservationPoseMismatchError(rotation_deg=rotation_deg)


__all__ = [
    "CalibrationNotReadyError",
    "ObservationPoseMismatchError",
    "PLANE_SLOT_BLOCK_TOP",
    "PLANE_SLOT_FLOOR",
    "PlaneNotCalibratedError",
    "OpenCVDetectionBatch",
    "OpenCVDetectBackend",
    "validate_observation_pose",
]
