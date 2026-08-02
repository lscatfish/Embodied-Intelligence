"""OpenCVDetectBackend：组合 detector + homography + 图像读取。

多层标定：models 以 "waypoint@layer"（无用途）或 "waypoint@purpose:layer"（用途文件夹，
issue #159）为键，defaults 记录各作用域的默认层；识别按（观察位, 用途, 层）取模型，
缺省用该作用域默认层。reload/remove 支持标定热更新（免重启）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import cv2

from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.opencv.detector import ColorDetector
from embodied_agent.vision.opencv.homography import (
    CALIB_DIR,
    PURPOSE_LABELS,
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSES,
    HomographyModel,
)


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


def _key(waypoint: str, layer: str, purpose: str | None = None) -> str:
    if purpose is not None:
        return f"{waypoint}@{purpose}:{layer}"
    return f"{waypoint}@{layer}"


def _dkey(waypoint: str, purpose: str | None = None) -> str:
    """默认层标记的键：无用途观察位按 waypoint，用途作用域按 waypoint#purpose。"""
    if purpose is not None:
        return f"{waypoint}#{purpose}"
    return waypoint


@dataclass
class OpenCVDetectionBatch:
    """同一次 CAPTURE 的世界坐标对象、像素检测结果和原图路径。"""

    objects: list[VisionObject]
    detections: list[dict]
    image_path: str
    layer: str | None = None
    purpose: str | None = None  # 解算所用层所在的用途文件夹（issue #159）
    color_profile: str | None = None


class OpenCVDetectBackend:
    """OpenCV 检测后端。持有 VmClient 用于 CAPTURE 拍照，本地做检测 + 坐标解算。"""

    def __init__(
        self,
        models: dict[str, HomographyModel] | None = None,
        image_dir: str = "./data/images",
        detector: ColorDetector | None = None,
        vm_client=None,
        defaults: dict[str, str] | None = None,
        base_dir: Path | str = CALIB_DIR,
        color_profiles: ColorProfileStore | None = None,
        detection: DetectionService | None = None,
    ):
        self._models: dict[str, HomographyModel] = models or {}  # 键 "waypoint@layer"
        self._defaults: dict[str, str] = defaults or {}  # waypoint -> 默认层名
        self._image_dir = image_dir
        self._vm_client = vm_client  # VmClient | None（用于 CAPTURE 拍照）
        self._base_dir = base_dir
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
        return len(self._models)

    def runtime_readiness(self, required_colors: dict[str, set[str]]) -> list[dict]:
        """返回正式 OpenCV 任务所需默认层与逐色档案状态，不触发任何运动或拍照。

        有用途观察位（issue #159）按用途文件夹逐个检查：任一用途缺层即该条 not ok。
        """
        items: list[dict] = []
        for waypoint, colors in required_colors.items():
            purposes = PURPOSES if HomographyModel.waypoint_has_purposes(waypoint) else (None,)
            for purpose in purposes:
                default_layer = self._defaults.get(_dkey(waypoint, purpose))
                homography_ok = default_layer is not None and _key(waypoint, default_layer, purpose) in self._models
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
        backend = cls(
            models={},
            image_dir=image_dir,
            detector=detector,
            vm_client=vm_client,
            base_dir=base_dir,
            color_profiles=color_profiles,
            detection=detection,
        )
        base = Path(base_dir)
        HomographyModel.migrate_legacy(base)
        if base.exists():
            for wp_dir in sorted(p for p in base.iterdir() if p.is_dir()):
                backend.reload(wp_dir.name)
        return backend

    def reload(self, waypoint: str) -> None:
        """热更新：重新加载该观察位的全部层与各作用域默认层标记（标定完成/删层/切默认后调用）。"""
        self.remove(waypoint)
        purposes = PURPOSES if HomographyModel.waypoint_has_purposes(waypoint) else (None,)
        for purpose in purposes:
            for model in HomographyModel.list_layers(waypoint, self._base_dir, purpose=purpose):
                self._models[_key(waypoint, model.layer, purpose)] = model
            default = HomographyModel.default_layer_name(waypoint, self._base_dir, purpose=purpose)
            if default:
                self._defaults[_dkey(waypoint, purpose)] = default

    def remove(self, waypoint: str) -> None:
        """移除该观察位的全部层（观察位标定整体失效时）。颜色档案缓存同步失效。"""
        prefix = f"{waypoint}@"
        for key in [k for k in self._models if k.startswith(prefix)]:
            del self._models[key]
        for key in [k for k in self._defaults if k == waypoint or k.startswith(f"{waypoint}#")]:
            del self._defaults[key]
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
        model = self._resolve_model(waypoint, layer, purpose)
        path = await self._capture_once()
        return await self._detect_from_image(model, path, color, waypoint, capture_pose)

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
        model = self._resolve_model(waypoint, layer, purpose)
        path = await self._capture_once()
        return {color: await self._detect_from_image(model, path, color, waypoint, capture_pose) for color in colors}

    async def _capture_once(self) -> str:
        """CAPTURE 一次并返回最新图路径。"""
        if self._vm_client is not None:
            await self._vm_client.capture_task_card()
        return self._latest_image()

    async def _detect_from_image(
        self, model: HomographyModel, path: str, color: str, waypoint: str, capture_pose: RobotPose
    ) -> OpenCVDetectionBatch:
        """对已有图像做单色检测 + 绝对坐标解算（不触发拍照）。"""
        color_en = to_en(color)
        profile = self.color_profiles.profile_for(waypoint, color_en)
        detections = await asyncio.to_thread(self._detect_sync, path, color, waypoint)

        current_pose_xy = (capture_pose.x, capture_pose.y)
        results = []
        for det in detections:
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"])
            x_mm, y_mm = self._compensate_displacement(x_mm, y_mm, current_pose_xy=current_pose_xy, model=model)
            angle_deg = model.transform_angle(det["corners_px"])
            results.append(
                # z=标定层 anchor_z（≈物块顶面法兰 Z）：抓放工作高度的唯一来源（issue #125 撞机修复）
                VisionObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=model.anchor_z, angle=angle_deg, capture_pose=capture_pose)
            )
        return OpenCVDetectionBatch(
            objects=results,
            detections=detections,
            image_path=path,
            layer=model.layer,
            purpose=model.purpose,
            color_profile="calibrated" if profile is not None else "default",
        )

    def _resolve_model(self, waypoint: str, layer: str | None, purpose: str | None = None) -> HomographyModel:
        """按（观察位, 用途, 层）取标定模型。层缺省用该作用域默认层；错误分类见 CalibrationNotReadyError。"""
        layer_name = layer or self._defaults.get(_dkey(waypoint, purpose))
        if layer_name is None:
            raise CalibrationNotReadyError("uncalibrated", waypoint, purpose=purpose)
        model = self._models.get(_key(waypoint, layer_name, purpose))
        if model is None:
            reason = "layer_not_found" if layer else "uncalibrated"
            raise CalibrationNotReadyError(reason, waypoint, layer_name, purpose=purpose)
        return model

    # ─── 用途层解析（issue #159：用途 = 子文件夹，零跨用途回退） ───

    def purpose_layer(self, waypoint: str, purpose: str) -> str | None:
        """用途文件夹的默认层名（须已加载）。文件夹为空/未加载返回 None——调用方显式报错，零回退。"""
        name = HomographyModel.purpose_layer_name(waypoint, purpose, self._base_dir)
        if name is not None and _key(waypoint, name, purpose) in self._models:
            return name
        return None

    def place_anchor_z(self, waypoint: str) -> float | None:
        """放置工作高度：槽内物块层文件夹默认层的 anchor_z。

        缺失返回 None——业务层必须显式报错（issue #159 零回退）：回退到别的层
        意味着用错高度，是 #125 撞机事故的同类风险。
        """
        layer = self.purpose_layer(waypoint, PURPOSE_TRAY_BLOCK_TOP)
        model = self._models.get(_key(waypoint, layer, PURPOSE_TRAY_BLOCK_TOP)) if layer else None
        # getattr 宽容：测试替身可能以裸对象充当模型（无 anchor_z 字段时按未标定处理）
        return getattr(model, "anchor_z", None) if model is not None else None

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
        self, x_mm: float, y_mm: float, *, current_pose_xy: tuple[float, float], model: HomographyModel
    ) -> tuple[float, float]:
        """位移补偿：相机从标定位平移到当前位时，修正世界坐标。

        current_pose_xy: 当前机器人 XY (m)
        model.calibration_pose: 标定时机器人 XY (m)
        """
        if model.calibration_pose is None:
            return (x_mm, y_mm)
        dx_mm = (current_pose_xy[0] - model.calibration_pose[0]) * 1000.0
        dy_mm = (current_pose_xy[1] - model.calibration_pose[1]) * 1000.0
        return (x_mm + dx_mm, y_mm + dy_mm)

    @staticmethod
    def average_detections(detections: list[tuple[float, float]]) -> tuple[float, float]:
        """K 点采样取平均。detections: [(x_mm, y_mm), ...]"""
        if not detections:
            return (0.0, 0.0)
        n = len(detections)
        avg_x = sum(d[0] for d in detections) / n
        avg_y = sum(d[1] for d in detections) / n
        return (avg_x, avg_y)
