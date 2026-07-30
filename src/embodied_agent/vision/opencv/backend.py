"""OpenCVDetectBackend：组合 detector + homography + 图像读取。

多层标定：models 以 "waypoint@layer" 为键，defaults 记录各观察位的默认层；
识别按（观察位, 层）取模型，缺省用默认层。reload/remove 支持标定热更新（免重启）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import cv2

from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detector import ColorDetector
from embodied_agent.vision.opencv.homography import CALIB_DIR, HomographyModel


class CalibrationNotReadyError(RuntimeError):
    """标定未就绪。reason 机器可读，路由层据此给引导文案：

    - "uncalibrated"：该观察位没有任何标定层 → 引导去九点标定页标定
    - "layer_not_found"：指定的标定层不存在 → 引导检查层名或标定该层
    """

    def __init__(self, reason: str, waypoint: str, layer: str | None = None):
        self.reason = reason
        self.waypoint = waypoint
        self.layer = layer
        if reason == "uncalibrated":
            msg = f"观察位 {waypoint} 未标定（无任何标定层），请先在九点标定页完成标定"
        else:
            msg = f"观察位 {waypoint} 没有标定层 {layer!r}，请检查层名或先标定该层"
        super().__init__(msg)


def _key(waypoint: str, layer: str) -> str:
    return f"{waypoint}@{layer}"


# find_candidates：同块去重的中心距（px）
_DEDUPE_DIST_PX = 80
# 碎片过滤下限 = 画面面积 × 比例（1_2 警示牌 1028px² / 6.3MP ≈ 0.016%）。
# 故意不用"最大候选面积×比例"：坏样本罩住桌面时巨型误检会把下限撑过真块（红托盘被误杀事件）
_FRAGMENT_IMG_RATIO = 0.0005
# 同一观察平面的综合色块面积应接近中位数；真实完整色块均落在 ±25%，更偏离的视为局部或异常框。
_UNIFORM_AREA_MIN_FACTOR = 0.75
_UNIFORM_AREA_MAX_FACTOR = 1.25
_UNIFORM_AREA_MIN_COUNT = 3


@dataclass
class OpenCVDetectionBatch:
    """同一次 CAPTURE 的世界坐标对象、像素检测结果和原图路径。"""

    objects: list[VisionObject]
    detections: list[dict]
    image_path: str
    layer: str | None = None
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
    ):
        self._models: dict[str, HomographyModel] = models or {}  # 键 "waypoint@layer"
        self._defaults: dict[str, str] = defaults or {}  # waypoint -> 默认层名
        self._image_dir = image_dir
        self._detector = detector or ColorDetector()
        self._vm_client = vm_client  # VmClient | None（用于 CAPTURE 拍照）
        self._base_dir = base_dir
        self._color_profiles = color_profiles or ColorProfileStore()

    @property
    def color_profiles(self) -> ColorProfileStore:
        """颜色档案存储（标定页写盘与本后端检测共用同一实例，缓存天然一致）。"""
        return self._color_profiles

    @property
    def loaded_layer_count(self) -> int:
        """已加载的标定层总数（启动日志用）。"""
        return len(self._models)

    def runtime_readiness(self, required_colors: dict[str, set[str]]) -> list[dict]:
        """返回正式 OpenCV 任务所需默认层与逐色档案状态，不触发任何运动或拍照。"""
        items: list[dict] = []
        for waypoint, colors in required_colors.items():
            default_layer = self._defaults.get(waypoint)
            homography_ok = default_layer is not None and _key(waypoint, default_layer) in self._models
            items.append(
                {
                    "kind": "homography",
                    "waypoint": waypoint,
                    "ok": homography_ok,
                    "layer": default_layer,
                    "reason": None if homography_ok else "default_homography_missing",
                }
            )
            for color in sorted(colors):
                profile_ok = self._color_profiles.profile_for(waypoint, color) is not None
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
    ) -> OpenCVDetectBackend:
        """扫描标定目录，加载全部观察位的全部层（cli 启动与热更新共用同一套加载逻辑）。"""
        backend = cls(
            models={},
            image_dir=image_dir,
            detector=detector,
            vm_client=vm_client,
            base_dir=base_dir,
            color_profiles=color_profiles,
        )
        base = Path(base_dir)
        HomographyModel.migrate_legacy(base)
        if base.exists():
            for wp_dir in sorted(p for p in base.iterdir() if p.is_dir()):
                backend.reload(wp_dir.name)
        return backend

    def reload(self, waypoint: str) -> None:
        """热更新：重新加载该观察位的全部层与默认层标记（标定完成/删层/切默认后调用）。"""
        self.remove(waypoint)
        for model in HomographyModel.list_layers(waypoint, self._base_dir):
            self._models[_key(waypoint, model.layer)] = model
        default = HomographyModel.default_layer_name(waypoint, self._base_dir)
        if default:
            self._defaults[waypoint] = default

    def remove(self, waypoint: str) -> None:
        """移除该观察位的全部层（观察位标定整体失效时）。颜色档案缓存同步失效。"""
        prefix = f"{waypoint}@"
        for key in [k for k in self._models if k.startswith(prefix)]:
            del self._models[key]
        self._defaults.pop(waypoint, None)
        self._color_profiles.reload(waypoint)

    async def detect(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标 VisionObject 列表（x/y 米，angle 度，世界系）。

        layer: 标定层名；None 时用该观察位的默认层。
        capture_pose: 拍照位姿，用于位移补偿（多点采样：相机从标定位平移到当前位）。
        拍照统一经 VmClient CAPTURE 后取最新图。
        """
        batch = await self.detect_with_evidence(color, waypoint, capture_pose, layer=layer)
        return batch.objects

    async def detect_with_evidence(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
    ) -> OpenCVDetectionBatch:
        """检测并保留同一次 CAPTURE 的像素结果和图片路径，供权威校核接口展示。"""
        model = self._resolve_model(waypoint, layer)

        if self._vm_client is not None:
            await self._vm_client.capture_task_card()
        path = self._latest_image()
        color_en = to_en(color)
        profile = self._color_profiles.profile_for(waypoint, color_en)
        detections = await asyncio.to_thread(self._detect_sync, path, color, waypoint)

        current_pose_xy = (capture_pose.x, capture_pose.y)
        results = []
        for det in detections:
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"])
            x_mm, y_mm = self._compensate_displacement(x_mm, y_mm, current_pose_xy=current_pose_xy, model=model)
            angle_deg = model.transform_angle(det["corners_px"])
            results.append(
                VisionObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=0.0, angle=angle_deg, capture_pose=capture_pose)
            )
        return OpenCVDetectionBatch(
            objects=results,
            detections=detections,
            image_path=path,
            layer=model.layer,
            color_profile="calibrated" if profile is not None else "default",
        )

    def _resolve_model(self, waypoint: str, layer: str | None) -> HomographyModel:
        """按（观察位, 层）取标定模型。层缺省用默认层；错误三分见 CalibrationNotReadyError。"""
        layer_name = layer or self._defaults.get(waypoint)
        if layer_name is None:
            raise CalibrationNotReadyError("uncalibrated", waypoint)
        model = self._models.get(_key(waypoint, layer_name))
        if model is None:
            reason = "layer_not_found" if layer else "uncalibrated"
            raise CalibrationNotReadyError(reason, waypoint, layer_name)
        return model

    def _detect_sync(self, path: str, color: str, waypoint: str | None = None) -> list[dict]:
        """同步检测（在 to_thread 中执行，不阻塞事件循环）。waypoint 有颜色档案时按档案过滤。"""
        image = cv2.imread(path)
        if image is None:
            raise FileNotFoundError(f"无法读取图像: {path}")
        color_en = to_en(color)
        profile = self._color_profiles.profile_for(waypoint, color_en) if waypoint else None
        return self._detector.detect(image, color_en, profile=profile)

    def detect_pixels(self, image, color: str, waypoint: str | None = None) -> tuple[list[dict], str]:
        """调试用：对内存中的图像做检测，返回 (候选列表, 档案状态)。

        档案状态："calibrated" = 用了该观察位的颜色档案；"default" = 无档案回退默认阈值。
        """
        color_en = to_en(color)
        profile = self._color_profiles.profile_for(waypoint, color_en) if waypoint else None
        detections = self._detector.detect(image, color_en, profile=profile)
        return detections, ("calibrated" if profile is not None else "default")

    def find_candidates(self, image, waypoint: str | None = None) -> list[dict]:
        """颜色标定页用：全 6 色扫描汇总候选色块，标注猜测色。

        候选来源取并集：该观察位有颜色档案时档案检测（框准、色对）+ 默认阈值检测
        （召回兜底——重做标定的场景正是旧档案已失效，单靠旧范围会把要重采的块漏掉）；
        同一色块两路都检出时按中心距去重，档案命中优先（猜测色以档案为准）。
        最后按画面面积比例下限过滤碎片；候选不少于 3 个时，再按中位面积 ±25%
        过滤局部或异常框，保证同一观察平面的综合色块面积近似一致。
        """
        raw: list[tuple[str, dict, bool]] = []  # (颜色, 检出, 是否档案命中)
        for color in sorted(self._detector.colors()):
            profile = self._color_profiles.profile_for(waypoint, color) if waypoint else None
            if profile is not None:
                for det in self._detector.detect(image, color, profile=profile):
                    raw.append((color, det, True))
            for det in self._detector.detect(image, color):
                raw.append((color, det, False))

        # 去重：档案命中排前，中心距 < _DEDUPE_DIST_PX 视为同一块
        kept: list[tuple[str, dict, bool]] = []
        for color, det, is_profile in sorted(raw, key=lambda t: not t[2]):
            if all(
                (det["center_u"] - k[1]["center_u"]) ** 2 + (det["center_v"] - k[1]["center_v"]) ** 2
                > _DEDUPE_DIST_PX**2
                for k in kept
            ):
                kept.append((color, det, is_profile))

        # 同色嵌套碎片合并（整盘 + 盘中一条的场景），跨色保留（红块压黄托盘是两个目标）
        by_color: dict[str, list[dict]] = {}
        for color, det, _ in kept:
            by_color.setdefault(color, []).append(det)
        contained_free = []
        for color, dets in by_color.items():
            kept_ids = {id(d) for d in ColorDetector.drop_contained(dets)}
            contained_free.extend((color, d) for d in dets if id(d) in kept_ids)

        if not contained_free:
            return []
        img_area = image.shape[0] * image.shape[1]
        floor = img_area * _FRAGMENT_IMG_RATIO
        area_candidates = [(color, det) for color, det in contained_free if det["area"] >= floor]
        if len(area_candidates) >= _UNIFORM_AREA_MIN_COUNT:
            reference_area = median(det["area"] for _, det in area_candidates)
            area_candidates = [
                (color, det)
                for color, det in area_candidates
                if reference_area * _UNIFORM_AREA_MIN_FACTOR <= det["area"] <= reference_area * _UNIFORM_AREA_MAX_FACTOR
            ]

        candidates = []
        for color, det in area_candidates:
            candidates.append(
                {
                    "index": len(candidates),
                    "guessed_color": color,
                    "center_u": det["center_u"],
                    "center_v": det["center_v"],
                    "area": det["area"],
                    "corners_px": det["corners_px"],
                }
            )
        return candidates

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
