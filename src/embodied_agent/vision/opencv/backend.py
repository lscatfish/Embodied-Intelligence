"""OpenCVDetectBackend：组合 detector + 标定层目录快照 + 图像读取。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import cv2

from embodied_agent.calibration.homography_catalog import (
    CALIB_DIR,
    PURPOSE_LABELS,
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_WAYPOINTS,
    PURPOSES,
    CatalogView,
    HomographyCatalog,
    InvalidLayerScopeError,
    LayerNotFoundError,
    StoredLayer,
)
from embodied_agent.calibration.placement import quaternion_angle_deg
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.opencv.detector import ColorDetector


class CalibrationNotReadyError(RuntimeError):
    """标定未就绪。reason 机器可读，路由层据此给引导文案：

    - "uncalibrated"：该观察位（或指定用途文件夹）没有任何标定层 → 引导去九点标定页标定
    - "layer_not_found"：指定的标定层不存在 → 引导检查层名或标定该层

    purpose（issue #159）：错误发生在哪个用途文件夹作用域，None = 无用途平铺。
    """

    def __init__(self, reason: str, waypoint: str, layer: str | None = None, purpose: str | None = None):
        self.reason = reason
        self.waypoint = waypoint
        self.layer = layer
        self.purpose = purpose
        scope = f"观察位 {waypoint} 的「{PURPOSE_LABELS[purpose]}」" if purpose else f"观察位 {waypoint}"
        if reason == "uncalibrated":
            msg = f"{scope}未标定（无任何标定层），请先在九点标定页完成标定"
        else:
            msg = f"{scope}没有标定层 {layer!r}，请检查层名或先标定该层"
        super().__init__(msg)


class ObservationPoseMismatchError(RuntimeError):
    """拍照法兰的 Z/旋转超出 Homography 可接受容差。"""

    def __init__(self, *, delta_z_m: float, rotation_deg: float):
        self.delta_z_m = delta_z_m
        self.rotation_deg = rotation_deg
        super().__init__(
            f"观察位姿超限：|ΔZ|={abs(delta_z_m) * 1000:.1f}mm（限 5mm），"
            f"旋转夹角={rotation_deg:.2f}°（限 1°）"
        )


@dataclass
class OpenCVDetectionBatch:
    """同一次 CAPTURE 的世界坐标对象、像素检测结果和原图路径。"""

    objects: list[VisionObject]
    detections: list[dict]
    image_path: str
    layer: str | None = None
    purpose: str | None = None  # 解算所用层所在的用途文件夹（issue #159）
    color_profile: str | None = None
    calibration_pose: RobotPose | None = None
    capture_pose: RobotPose | None = None
    displacement_xy_m: tuple[float, float] = (0.0, 0.0)


class OpenCVDetectBackend:
    """OpenCV 检测后端。持有 VmClient 用于 CAPTURE 拍照，本地做检测 + 坐标解算。"""

    def __init__(
        self,
        calibrations: CatalogView | None = None,
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        vm_client=None,
        base_dir: Path | str = CALIB_DIR,
        color_profiles: ColorProfileStore | None = None,
        detection: DetectionService | None = None,
        catalog: HomographyCatalog | None = None,
    ):
        self._calibrations = {view.waypoint: view for view in calibrations.waypoints} if calibrations else {}
        self._image_dir = image_dir
        self._vm_client = vm_client  # VmClient | None（用于 CAPTURE 拍照）
        self._catalog = catalog or HomographyCatalog(base_dir)
        # 像素级检测统一委托 DetectionService（issue #94：策略显式化）。
        # 未注入时按 detector/color_profiles 参数现场组合（测试与独立用法保持兼容）。
        self._detection = detection or DetectionService(detector=detector, color_profiles=color_profiles)

    @property
    def color_profiles(self) -> ColorProfileStore:
        """颜色档案存储（检测服务持有的共享实例，标定页写盘与本后端检测缓存天然一致）。"""
        return self._detection.color_profiles

    @property
    def loaded_layer_count(self) -> int:
        """已加载的标定层总数（启动日志用）。"""
        return sum(len(scope.layers) for view in self._calibrations.values() for scope in view.scopes)

    def runtime_readiness(self, required_colors: dict[str, set[str]]) -> list[dict]:
        """返回正式 OpenCV 任务所需默认层与逐色档案状态，不触发任何运动或拍照。

        有用途观察位（issue #159）按用途文件夹逐个检查：任一用途缺层即该条 not ok。
        """
        items: list[dict] = []
        for waypoint, colors in required_colors.items():
            purposes = PURPOSES if waypoint in PURPOSE_WAYPOINTS else (None,)
            for purpose in purposes:
                view = self._calibrations.get(waypoint)
                scope = view.scope(purpose) if view is not None else None
                default_layer = scope.default.ref.name if scope is not None and scope.default is not None else None
                homography_ok = default_layer is not None
                items.append(
                    {
                        "kind": "homography",
                        "waypoint": waypoint,
                        "ok": homography_ok,
                        "layer": default_layer,
                        "purpose": purpose,
                        "reason": None if homography_ok else "default_homography_missing",
                    }
                )
            for color in sorted(colors):
                profile_ok = self.color_profiles.profile_for(waypoint, color) is not None
                items.append(
                    {
                        "kind": "color_profile",
                        "waypoint": waypoint,
                        "color": color,
                        "ok": profile_ok,
                        "reason": None if profile_ok else "color_profile_missing",
                    }
                )
        return items

    @classmethod
    def load_all(
        cls,
        base_dir: Path | str = CALIB_DIR,
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        vm_client=None,
        color_profiles: ColorProfileStore | None = None,
        detection: DetectionService | None = None,
    ) -> OpenCVDetectBackend:
        """扫描标定目录，加载全部观察位的全部层（cli 启动与热更新共用同一套加载逻辑）。"""
        catalog = HomographyCatalog(base_dir)
        return cls(
            calibrations=catalog.inventory(),
            image_dir=image_dir,
            detector=detector,
            vm_client=vm_client,
            base_dir=base_dir,
            color_profiles=color_profiles,
            detection=detection,
            catalog=catalog,
        )

    def reload(self, waypoint: str) -> None:
        """热更新：重新加载该观察位的全部层与各作用域默认层标记（标定完成/删层/切默认后调用）。"""
        self._calibrations[waypoint] = self._catalog.inspect(waypoint)
        self.color_profiles.reload(waypoint)

    def remove(self, waypoint: str) -> None:
        """移除该观察位的全部层（观察位标定整体失效时）。颜色档案缓存同步失效。"""
        self._calibrations.pop(waypoint, None)
        self.color_profiles.reload(waypoint)

    async def detect(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标 VisionObject 列表（x/y/z 米，angle 度，世界系）。

        layer: 标定层名；None 时用该作用域的默认层。
        purpose: 用途文件夹作用域（issue #159）；None = 无用途平铺。
        capture_pose: 拍照位姿，用于位移补偿（多点采样：相机从标定位平移到当前位）。
        z 取标定层 anchor_z（≈物块顶面法兰 Z），供抓放高度解算（issue #125）。
        拍照统一经 VmClient CAPTURE 后取最新图。
        """
        batch = await self.detect_with_evidence(color, waypoint, capture_pose, layer=layer, purpose=purpose)
        return batch.objects

    async def detect_with_evidence(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> OpenCVDetectionBatch:
        """检测并保留同一次 CAPTURE 的像素结果和图片路径，供权威校核接口展示。"""
        calibration = self._resolve_layer(waypoint, layer, purpose)
        self._validate_observation_pose(calibration, capture_pose)
        path = await self._capture_once()
        return await self._detect_from_image(calibration, path, color, waypoint, capture_pose)

    async def detect_colors(
        self,
        colors: list[str],
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> dict[str, OpenCVDetectionBatch]:
        """一次拍照、同帧多色检测（issue #208 站位外循环建图）：每站位只 CAPTURE 一次。

        检测输入是已拍照片，多色共用同一图像路径逐色检测，各色结果与逐色
        detect_with_evidence 等价（场景静态，同站位照片内容一致）。
        """
        calibration = self._resolve_layer(waypoint, layer, purpose)
        self._validate_observation_pose(calibration, capture_pose)
        path = await self._capture_once()
        return {
            color: await self._detect_from_image(calibration, path, color, waypoint, capture_pose) for color in colors
        }

    async def _capture_once(self) -> str:
        """CAPTURE 一次并返回最新图路径。"""
        if self._vm_client is not None:
            await self._vm_client.capture_task_card()
        return self._latest_image()

    async def _detect_from_image(
        self, calibration: StoredLayer, path: str, color: str, waypoint: str, capture_pose: RobotPose
    ) -> OpenCVDetectionBatch:
        """对已有图像做单色检测 + 绝对坐标解算（不触发拍照）。"""
        model = calibration.model
        color_en = to_en(color)
        profile = self.color_profiles.profile_for(waypoint, color_en)
        detections = await asyncio.to_thread(self._detect_sync, path, color, waypoint)

        delta_xy_m = (
            capture_pose.x - calibration.calibration_pose.x,
            capture_pose.y - calibration.calibration_pose.y,
        )
        results = []
        for det in detections:
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"])
            x_mm, y_mm = self._compensate_displacement(
                x_mm,
                y_mm,
                current_pose_xy=(capture_pose.x, capture_pose.y),
                calibration_pose=calibration.calibration_pose,
            )
            angle_deg = model.transform_angle(det["corners_px"])
            results.append(
                # z=标定层 anchor_z（≈物块顶面法兰 Z）：抓放工作高度的唯一来源（issue #125 撞机修复）
                VisionObject(
                    x=x_mm / 1000.0,
                    y=y_mm / 1000.0,
                    z=calibration.anchor_z,
                    angle=angle_deg,
                    capture_pose=capture_pose,
                )
            )
        return OpenCVDetectionBatch(
            objects=results,
            detections=detections,
            image_path=path,
            layer=calibration.ref.name,
            purpose=calibration.ref.scope.purpose,
            color_profile="calibrated" if profile is not None else "default",
            calibration_pose=calibration.calibration_pose,
            capture_pose=capture_pose,
            displacement_xy_m=delta_xy_m,
        )

    def _resolve_layer(self, waypoint: str, layer: str | None, purpose: str | None = None) -> StoredLayer:
        """按（观测点, 用途层, 标定层）解析不可变目录快照。"""
        view = self._calibrations.get(waypoint)
        if view is None:
            raise CalibrationNotReadyError("uncalibrated", waypoint, purpose=purpose)
        try:
            scope = view.scope(purpose)
            return scope.resolve(layer)
        except (InvalidLayerScopeError, LayerNotFoundError) as exc:
            reason = "layer_not_found" if layer is not None else "uncalibrated"
            raise CalibrationNotReadyError(reason, waypoint, layer, purpose=purpose) from exc

    # ─── 用途层解析（issue #159：用途 = 子文件夹，零跨用途回退） ───

    def purpose_layer(self, waypoint: str, purpose: str) -> str | None:
        """用途文件夹的默认层名（须已加载）。文件夹为空/未加载返回 None——调用方显式报错，零回退。"""
        view = self._calibrations.get(waypoint)
        if view is None:
            return None
        try:
            default = view.scope(purpose).default
        except ValueError:
            return None
        return default.ref.name if default is not None else None

    def place_anchor_z(self, waypoint: str) -> float | None:
        """放置工作高度：槽内物块层文件夹默认层的 anchor_z。

        缺失返回 None——业务层必须显式报错（issue #159 零回退）：回退到别的层
        意味着用错高度，是 #125 撞机事故的同类风险。
        """
        view = self._calibrations.get(waypoint)
        if view is None:
            return None
        try:
            layer = view.scope(PURPOSE_TRAY_BLOCK_TOP).default
        except ValueError:
            return None
        return layer.anchor_z if layer is not None else None

    def _detect_sync(self, path: str, color: str, waypoint: str | None = None) -> list[dict]:
        """同步检测（在 to_thread 中执行，不阻塞事件循环）。waypoint 有颜色档案时按档案过滤。"""
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        # 工作检测策略=仅档案（无档案回退默认阈值）
        detections, _ = self._detection.detect(image, color, waypoint, policy=SearchPolicy.PROFILE_THEN_DEFAULT)
        return detections

    def detect_pixels(self, image, color: str, waypoint: str | None = None) -> tuple[list[dict], str]:
        """调试用：对内存中的图像做检测，返回 (候选列表, 档案状态)。

        档案状态："calibrated" = 用了该观察位的颜色档案；"default" = 无档案回退默认阈值。
        """
        return self._detection.detect(image, color, waypoint, policy=SearchPolicy.PROFILE_THEN_DEFAULT)

    def find_candidates(self, image, waypoint: str | None = None) -> list[dict]:
        """颜色标定页用：全 6 色扫描汇总候选色块（委托 DetectionService，策略=档案∪默认并集）。"""
        return self._detection.find_candidates(image, waypoint)

    def _latest_image(self) -> str:
        """取最新 00_*.jpeg / 00_*.jpg（按文件名倒序 = 时间戳倒序），与 VmClient 选择器一致。"""
        img_dir = Path(self._image_dir)
        files = sorted(
            [*img_dir.glob("00_*.jpeg"), *img_dir.glob("00_*.jpg")],
            key=lambda f: f.name,
            reverse=True,
        )
        if not files:
            raise FileNotFoundError(f"图像目录为空: {self._image_dir}")
        return str(files[0])

    def _compensate_displacement(
        self,
        x_mm: float,
        y_mm: float,
        *,
        current_pose_xy: tuple[float, float],
        calibration_pose: RobotPose,
    ) -> tuple[float, float]:
        """位移补偿：相机从标定位平移到当前位时，修正世界坐标。

        current_pose_xy: 当前机器人 XY (m)
        calibration_pose: 标定时完整法兰位姿
        """
        dx_mm = (current_pose_xy[0] - calibration_pose.x) * 1000.0
        dy_mm = (current_pose_xy[1] - calibration_pose.y) * 1000.0
        return (x_mm + dx_mm, y_mm + dy_mm)

    @staticmethod
    def _validate_observation_pose(calibration: StoredLayer, capture_pose: RobotPose) -> None:
        delta_z_m = capture_pose.z - calibration.calibration_pose.z
        rotation_deg = quaternion_angle_deg(capture_pose.quaternion, calibration.calibration_pose.quaternion)
        if abs(delta_z_m) > 0.005 + 1e-12 or rotation_deg > 1.0 + 1e-9:
            raise ObservationPoseMismatchError(delta_z_m=delta_z_m, rotation_deg=rotation_deg)

    @staticmethod
    def average_detections(detections: list[tuple[float, float]]) -> tuple[float, float]:
        """K 点采样取平均。detections: [(x_mm, y_mm), ...]"""
        if not detections:
            return (0.0, 0.0)
        n = len(detections)
        avg_x = sum(d[0] for d in detections) / n
        avg_y = sum(d[1] for d in detections) / n
        return (avg_x, avg_y)
