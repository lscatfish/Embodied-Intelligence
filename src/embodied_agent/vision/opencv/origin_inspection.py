# SPDX-License-Identifier: Apache-2.0
"""源区原位检查与携带检查（issue #1813 工包 C 勘误定稿：vision 拥有实现）。

原位检查（inspect_source_origin）：抓取后的源区原位区域与抓取前基准帧比对，
四态裁决 empty / original_present / blocked / unknown——

① 原位区域还原：基准帧块顶轮廓先按 SOURCE_BLOCK 还原世界 XY（消去顶面透视），
   再视为台面 T 平面足迹分投两帧——当前位姿重投影得当前帧 ROI 与外侧环带
   （不拿原始像素轮廓当台面 footprint）；基准帧环带内界让开块体剪影像——
   同一世界足迹四角在台面 T 与块顶 SOURCE_BLOCK 两高度各重投影一次取八点
   凸包（竖直棱柱的针孔投影恰为顶/底面投影凸包，任意相机倾角下精确，不靠
   环带缓冲吸收视差），外界为足迹外扩；所有顶点及环带完整在图内，
   否则不可判定。
② 基准帧环带须干净：环带内不得有任何九色候选足迹/明显边界/曝光饱和，
   有效背景样本不足亦不可判定；背景外观用环带 Lab 稳健中位数与 MAD 表达。
③ 当前帧 ROI：九色候选覆盖或明确前景边界 → blocked；原色原规格原位块 →
   original_present；其余做背景比较——光照相对环带变化先按环带中位差归一化，
   再比较足迹内区域与参考背景。
④ 工程初值经 OriginInspectionPolicy 构造注入；像素 mask 与图像变换只在
   本模块实现一次。
⑤ 光照大变/未知遮挡/携带块盖 ROI/任务卡边界穿过/ROI 越界 → unknown 或
   blocked；只有正面背景证据充分才给视觉意义 empty（调用方结合携带检查
   裁决最终 empty）；单纯颜色零检出不等于 empty。

携带检查（inspect_carried_block）：两个同姿态横向基线观察帧上，随工具的
候选像素保持不变、台面候选按几何模型随相机平移变化——像素噪声与基线足以
区分时确认 carried，否则 unknown；只判本步持有/不存在，不求高度不建轨迹。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import hypot
from typing import Literal

import cv2
import numpy as np

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.vision.opencv.detection_service import DetectionService
from embodied_agent.vision.surface_geometry import (
    CarriedObservationFrame,
    ObservationSurface,
    OriginReference,
    TaskGeometry,
    edge_lengths_m,
    point_in_convex_polygon,
    stack_angle_delta_deg,
)
from robot_protocol.block_specs import block_edge_m
from robot_protocol.colors import to_en
from robot_protocol.placement_math import canonical_angle_from_corners
from robot_protocol.pose import RobotPose

# 环带内强边缘梯度阈值（Sobel 幅值，工程初值）：高于它的像素视为"边界/纹理"
_EDGE_GRAD_THRESHOLD = 64.0
# 环带最小样本像素数（低于即证据不足）
_MIN_BAND_PIXELS = 200
# 环带内边界相对块足迹的外扩余量（米）：块边缘检测框/fillPoly 取整伪影缓冲，
# 环带实际覆盖「足迹外 3mm ~ 3mm+ring_width」（规格 5-15mm 带的工程内缩）
_BAND_INNER_GAP_M = 0.003


@dataclass(frozen=True)
class OriginInspectionPolicy:
    """原位检查工程初值（issue #1813；构造注入，现场经验积累后校准）。"""

    ring_width_m: float = 0.010  # 足迹外侧环带宽度（规格带 5-15mm 取中值）
    min_valid_band_ratio: float = 0.80  # 有效背景样本（非饱和非边缘）占环带比例下限
    min_background_match_ratio: float = 0.95  # 足迹内匹配背景像素比例下限（empty 证据）
    lab_gate_base: float = 8.0  # Lab 每通道误差门基数（门 = max(base, scale·MAD)）
    lab_gate_mad_scale: float = 3.0
    blocked_area_ratio: float = 0.05  # 足迹内连续非背景面积比例上限（超过即 blocked）
    max_band_edge_ratio: float = 0.05  # 环带内强边缘像素比例上限（明显边界 → 不可判定）
    max_saturated_ratio: float = 0.10  # 环带内曝光饱和像素比例上限
    origin_center_tolerance_m: float = 0.003  # original_present 的原位中心门
    max_edge_error_m: float = 0.001  # original_present 的平均边长差门（与基准轮廓解算边长比较，系统偏差自吸收）
    # original_present 的角差门（mod 90 折叠语义）：与层判别复检门
    # SurfaceMeasurePolicy.angle_tolerance_deg 同口径（2°），正方形姿态偏离超门
    # 即非"原块原样在位"
    angle_tolerance_deg: float = 2.0
    lighting_shift_gate: float = 25.0  # 环带 Lab 中位差超此值（任一通道）判光照大变


@dataclass(frozen=True)
class CarriedInspectionPolicy:
    """携带检查工程初值（issue #1813；构造注入）。"""

    min_baseline_m: float = 0.02  # 两帧观察位横向基线下限（同位置不得假确认）
    noise_px: float = 8.0  # 像素噪声门（carried 假设下候选像素保持的范围）
    min_separation_px: float = 24.0  # 两假设预测像素分离下限（区分度不足 → unknown）


@dataclass(frozen=True)
class OriginInspection:
    """原位检查结果（issue #1813）。"""

    state: Literal["empty", "original_present", "blocked", "unknown"]
    image_path: str
    capture_pose: RobotPose
    geometry_fingerprint: str
    reason: str = ""

    def __log_summary__(self) -> str:
        """日志摘要：四态裁决 + 证据帧与指纹前缀（issue #1822 恢复结构化日志）。"""
        return (
            f"{type(self).__name__}(state={self.state} 帧={self.image_path or '-'} "
            f"指纹={self.geometry_fingerprint[:8]} reason={self.reason!r})"
        )


@dataclass(frozen=True)
class CarriedInspection:
    """携带检查结果（issue #1813）。"""

    state: Literal["carried", "not_carried", "unknown"]
    image_paths: tuple[str, str]
    reason: str = ""

    def __log_summary__(self) -> str:
        """日志摘要：携带判定 + 两观察帧（issue #1822 与 OriginInspection 同口径）。"""
        frames = ", ".join(path or "-" for path in self.image_paths)
        return f"{type(self).__name__}(state={self.state} 帧={frames} reason={self.reason!r})"


# ─── 图像区域工具（像素 mask 单点实现）───


def _polygon_mask(shape: tuple[int, ...], polygon_px: list[tuple[float, float]]) -> np.ndarray:
    """凸多边形像素 mask（fillPoly 唯一实现；坐标自动取整）。"""
    mask = np.zeros(shape[:2], dtype=np.uint8)
    box = np.array([(round(u), round(v)) for u, v in polygon_px], dtype=np.int32)
    cv2.fillPoly(mask, [box], 255)
    return mask


def _band_mask(
    shape: tuple[int, ...], outer_px: list[tuple[float, float]], inner_px: list[tuple[float, float]]
) -> np.ndarray:
    """环带 mask = 外多边形 − 内多边形。"""
    return cv2.bitwise_and(_polygon_mask(shape, outer_px), cv2.bitwise_not(_polygon_mask(shape, inner_px)))


def _point_in_band(
    point_px: tuple[float, float], outer_px: list[tuple[float, float]], inner_px: list[tuple[float, float]]
) -> bool:
    """像素点是否在环带内（外多边形内且内多边形外）。"""
    return point_in_convex_polygon(point_px, tuple(outer_px)) and not point_in_convex_polygon(point_px, tuple(inner_px))


def _polygon_vertices_in_image(polygon_px: list[tuple[float, float]], width: int, height: int) -> bool:
    """多边形全部顶点完整在图像内（留 1px 边界）。"""
    return all(1.0 <= u <= width - 2.0 and 1.0 <= v <= height - 2.0 for u, v in polygon_px)


def _scaled_polygon(polygon_px: list[tuple[float, float]], scale: float) -> list[tuple[float, float]]:
    """凸多边形按中心等比缩放（环带外边界构造）。"""
    center_u = sum(u for u, _ in polygon_px) / len(polygon_px)
    center_v = sum(v for _, v in polygon_px) / len(polygon_px)
    return [(center_u + (u - center_u) * scale, center_v + (v - center_v) * scale) for u, v in polygon_px]


def _band_stats(
    image: np.ndarray, band_mask: np.ndarray, *, policy: OriginInspectionPolicy
) -> tuple[np.ndarray, np.ndarray, np.ndarray, str | None]:
    """环带 Lab 稳健统计：返回 (有效样本 Lab[N,3], 中位数[3], MAD[3], 失败原因|None)。

    饱和（HSV V≥250）与强边缘（Sobel 幅值）像素视为无效样本——有效占比低于
    policy.min_valid_band_ratio 时该帧背景证据不可用（原因非 None、Lab 为空）。
    """
    band_pixels = image[band_mask > 0]
    if len(band_pixels) < _MIN_BAND_PIXELS:
        return np.zeros((0, 3)), np.zeros(3), np.zeros(3), "环带样本过少"
    hsv = cv2.cvtColor(band_pixels.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
    saturated = hsv[:, 2] >= 250
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    magnitude = np.hypot(grad_x, grad_y)
    edged = magnitude[band_mask > 0] > _EDGE_GRAD_THRESHOLD
    valid = ~(saturated | edged)
    if float(np.mean(valid)) < policy.min_valid_band_ratio:
        reason = "环带曝光饱和" if float(np.mean(saturated)) > policy.max_saturated_ratio else "环带纹理证据不足"
        return np.zeros((0, 3)), np.zeros(3), np.zeros(3), reason
    lab = cv2.cvtColor(band_pixels[valid].reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3)
    med = np.median(lab, axis=0)
    mad = np.median(np.abs(lab - med), axis=0)
    return lab, med, mad, None


def _mean_edge_m(world_mm: list[tuple[float, float]]) -> float:
    """世界四角平均边长（米）——边长原语复用 surface_geometry.edge_lengths_m（全仓单点）。"""
    return sum(edge_lengths_m(world_mm)) / 4.0


@dataclass(frozen=True)
class _Verdict:
    """四态判定子函数的结构化结论（主入口统一装配 OriginInspection）。"""

    state: str
    reason: str
    image_path: str = ""  # 空 = 当前帧；基准帧证据问题填基准帧路径


@dataclass(frozen=True)
class _OriginRegion:
    """原位区域还原结果：同一台面世界足迹在两帧上的 ROI/环带像素。"""

    roi_px: list[tuple[float, float]]  # 当前帧 ROI（台面足迹重投影）
    band_inner_px: list[tuple[float, float]]  # 当前帧环带内界
    outer_px: list[tuple[float, float]]  # 当前帧环带外界
    ref_inner_band_px: list[tuple[float, float]]  # 基准帧环带内界（块体剪影凸包 + 内缩缓冲）
    ref_outer_px: list[tuple[float, float]]  # 基准帧环带外界
    ref_edge_m: float  # 基准轮廓解算边长（规格比较基准）
    top_z: float  # SOURCE_BLOCK 接触高度


def _block_silhouette_px(
    model: GlobalCameraModel,
    world_corners_mm: list[tuple[float, float]],
    *,
    capture_pose: RobotPose,
    table_z: float,
    top_z: float,
) -> list[tuple[float, float]]:
    """块体剪影像（凸序顶点）：世界足迹四角分别在台面 T 与块顶 SOURCE_BLOCK 两高度
    重投影，取八点凸包——竖直棱柱的针孔投影恰为顶/底面投影的凸包，任意相机倾角
    下精确（斜装时顶面像相对足迹像的视差溢出被剪影天然覆盖，不靠缓冲吸收）。
    """
    points = [model.world_to_pixel(x, y, capture_pose=capture_pose, plane_touch_z=table_z) for x, y in world_corners_mm]
    points += [model.world_to_pixel(x, y, capture_pose=capture_pose, plane_touch_z=top_z) for x, y in world_corners_mm]
    hull = cv2.convexHull(np.array(points, dtype=np.float32)).reshape(-1, 2)
    return [(float(u), float(v)) for u, v in hull]


def _restore_origin_region(
    *, reference: OriginReference, capture_pose: RobotPose, geometry: TaskGeometry, policy: OriginInspectionPolicy
) -> _OriginRegion:
    """① 原位区域还原：基准帧块顶轮廓按 SOURCE_BLOCK 还原世界 XY（消去顶面透视），
    视为台面 T 平面足迹后分投两帧——当前位姿重投影得当前帧 ROI/环带（台面 T
    高度）；基准帧环带内界取块体剪影像（凸包，让开斜装视差溢出），外界为足迹
    外扩。不拿原始像素轮廓当台面 footprint。
    """
    model = geometry.model
    top_z = geometry.contact_z(ObservationSurface.SOURCE_BLOCK)
    world_corners_mm = model.transform_points(
        list(reference.corners_px), capture_pose=reference.capture_pose, plane_touch_z=top_z
    )
    table_z = geometry.table_touch_z_m
    edge_m = block_edge_m(reference.color)
    inner_ratio = (edge_m + 2.0 * _BAND_INNER_GAP_M) / edge_m
    outer_ratio = (edge_m + 2.0 * (_BAND_INNER_GAP_M + policy.ring_width_m)) / edge_m
    roi_px = [model.world_to_pixel(x, y, capture_pose=capture_pose, plane_touch_z=table_z) for x, y in world_corners_mm]
    ref_silhouette_px = _block_silhouette_px(
        model, world_corners_mm, capture_pose=reference.capture_pose, table_z=table_z, top_z=top_z
    )
    ref_outer_base_px = [
        model.world_to_pixel(x, y, capture_pose=reference.capture_pose, plane_touch_z=table_z)
        for x, y in world_corners_mm
    ]
    return _OriginRegion(
        roi_px=roi_px,
        band_inner_px=_scaled_polygon(roi_px, inner_ratio),
        outer_px=_scaled_polygon(roi_px, outer_ratio),
        ref_inner_band_px=_scaled_polygon(ref_silhouette_px, inner_ratio),
        ref_outer_px=_scaled_polygon(ref_outer_base_px, outer_ratio),
        ref_edge_m=_mean_edge_m(world_corners_mm),
        top_z=top_z,
    )


def _reference_band_background(
    *,
    reference: OriginReference,
    region: _OriginRegion,
    waypoint: str,
    detection: DetectionService,
    policy: OriginInspectionPolicy,
) -> tuple[np.ndarray, np.ndarray] | _Verdict:
    """② 基准帧环带检查：环带干净（无候选覆盖/强边界/曝光饱和）且背景证据充分。

    通过返回 (Lab 中位数, MAD)；不可判定返回 _Verdict（unknown，路径指基准帧）。
    """
    reference_img = cv2.imread(reference.image_path)
    if reference_img is None:
        return _Verdict("unknown", "原始基准图像不可读", reference.image_path)
    if not _polygon_vertices_in_image(region.ref_outer_px, *reference_img.shape[:2][::-1]):
        return _Verdict("unknown", "原始基准帧环带越界", reference.image_path)
    ref_band_mask = _band_mask(reference_img.shape, region.ref_outer_px, region.ref_inner_band_px)
    for candidate in detection.find_candidates(reference_img, waypoint):
        cand_center = (float(candidate["center_u"]), float(candidate["center_v"]))
        cand_corners = [(float(px[0]), float(px[1])) for px in candidate["corners_px"]]
        if _point_in_band(cand_center, region.ref_outer_px, region.ref_inner_band_px) or any(
            _point_in_band(corner, region.ref_outer_px, region.ref_inner_band_px) for corner in cand_corners
        ):
            return _Verdict("unknown", f"基准帧环带被 {candidate['guessed_color']} 候选覆盖", reference.image_path)
    _ref_lab, ref_med, ref_mad, ref_failure = _band_stats(reference_img, ref_band_mask, policy=policy)
    if ref_failure is not None:
        return _Verdict("unknown", f"基准帧{ref_failure}", reference.image_path)
    return ref_med, ref_mad


def _judge_candidate_occupation(
    *,
    reference: OriginReference,
    region: _OriginRegion,
    current_img: np.ndarray,
    capture_pose: RobotPose,
    geometry: TaskGeometry,
    waypoint: str,
    detection: DetectionService,
    policy: OriginInspectionPolicy,
) -> _Verdict | None:
    """③a 当前帧候选占用裁决：覆盖原位区域的九色候选按原色/原位/原规格/原姿态
    判 original_present，否则 blocked；无覆盖候选返回 None（转背景比较）。
    """
    model = geometry.model
    for candidate in detection.find_candidates(current_img, waypoint):
        cand_center = (float(candidate["center_u"]), float(candidate["center_v"]))
        cand_corners = [(float(px[0]), float(px[1])) for px in candidate["corners_px"]]
        occupies = point_in_convex_polygon(cand_center, tuple(region.outer_px)) or any(
            point_in_convex_polygon(corner, tuple(region.roi_px)) for corner in cand_corners
        )
        if not occupies:
            continue
        if candidate["guessed_color"] != to_en(reference.color):
            return _Verdict("blocked", f"原位被 {candidate['guessed_color']} 候选占用")
        center_wx, center_wy = model.transform(*cand_center, capture_pose=capture_pose, plane_touch_z=region.top_z)
        center_offset_m = hypot(
            center_wx / 1000.0 - reference.center_xy_m[0], center_wy / 1000.0 - reference.center_xy_m[1]
        )
        # 规格校验与基准轮廓解算边长对比（同源系统偏差自吸收）：检测角点相对名义
        # 边长有 ~1-3mm 系统外扩（形态学闭运算 + JPEG 边界羽化），与名义 30/28mm
        # 硬比会把原块判成异规格；两侧轮廓走同一检测/解算链路，差值只反映真实
        # 尺寸差与检测抖动（±0.3mm），1mm 门可辨 30/28（差 2mm）且过滤碎片。
        world_c = model.transform_points(cand_corners, capture_pose=capture_pose, plane_touch_z=region.top_z)
        cand_edge_m = _mean_edge_m(world_c)
        # 姿态校验（issue #1813 勘误：original_present 须原块"原样"在位）：候选
        # 规范角与基准角 mod 90 折叠差超门（默认 2°，与复检角差门同口径）即非
        # 原样——原位同色块被旋转时不判 original_present。
        angle_delta_deg = stack_angle_delta_deg(canonical_angle_from_corners(world_c), reference.angle_deg)
        if (
            center_offset_m <= policy.origin_center_tolerance_m
            and abs(cand_edge_m - region.ref_edge_m) <= policy.max_edge_error_m
            and abs(angle_delta_deg) <= policy.angle_tolerance_deg
        ):
            return _Verdict("original_present", "原色原规格原位原姿态块仍在原位")
        return _Verdict("blocked", "原位被同色块以异位/异规格/异姿态形态占用")
    return None


def _judge_background(
    *,
    region: _OriginRegion,
    current_img: np.ndarray,
    ref_med: np.ndarray,
    ref_mad: np.ndarray,
    policy: OriginInspectionPolicy,
) -> _Verdict:
    """③b 背景比较裁决（终局）：环带光照归一化后比较足迹内区域与参考背景——
    匹配充分 → empty；连续非背景连通域超门 → blocked；其余证据不足 → unknown。
    """
    cur_band_mask = _band_mask(current_img.shape, region.outer_px, region.band_inner_px)
    _cur_lab, cur_med, _cur_mad, cur_failure = _band_stats(current_img, cur_band_mask, policy=policy)
    if cur_failure is not None:
        return _Verdict("unknown", f"当前帧{cur_failure}")
    shift = cur_med - ref_med
    if np.any(np.abs(shift) > policy.lighting_shift_gate):
        return _Verdict("unknown", "光照大变，背景证据不可比")

    roi_mask = _polygon_mask(current_img.shape, region.roi_px)
    roi_pixels = current_img[roi_mask > 0]
    roi_lab = cv2.cvtColor(roi_pixels.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3)
    gates = np.maximum(policy.lab_gate_base, policy.lab_gate_mad_scale * ref_mad)
    normalized = roi_lab - shift  # 光照归一化：先按环带中位差平移再比较
    matched = np.all(np.abs(normalized - ref_med) <= gates, axis=1)
    if float(np.mean(matched)) >= policy.min_background_match_ratio:
        return _Verdict("empty", "正面背景证据充分：原位为台面背景（最终 empty 请结合携带检查裁决）")
    # 连续非背景区域（最大连通域占足迹比例）→ blocked；散点噪声 → unknown
    non_bg_2d = np.zeros(current_img.shape[:2], dtype=np.uint8)
    non_bg_2d[np.nonzero(roi_mask > 0)] = (~matched).astype(np.uint8)
    connectivity, _labels, stats, _centroids = cv2.connectedComponentsWithStats(non_bg_2d, connectivity=8)
    largest = max((stats[i, cv2.CC_STAT_AREA] for i in range(1, connectivity)), default=0)
    roi_area = int(np.count_nonzero(roi_mask))
    if roi_area > 0 and largest / roi_area > policy.blocked_area_ratio:
        return _Verdict("blocked", "足迹内存在连续非背景区域")
    return _Verdict("unknown", "背景匹配不足且无连续前景，证据不充分")


def inspect_source_origin(
    *,
    reference: OriginReference,
    current_image_path: str,
    capture_pose: RobotPose,
    waypoint: str,
    geometry: TaskGeometry,
    detection: DetectionService,
    policy: OriginInspectionPolicy | None = None,
) -> OriginInspection:
    """源区原位检查（issue #1813）：CPU 密集纯图像解析，调用方经 to_thread 卸载。

    编排四态判定子函数：① _restore_origin_region 还原两帧 ROI/环带 →
    ② _reference_band_background 基准帧环带背景证据 → ③ _judge_candidate_occupation
    候选占用裁决，无占用转 _judge_background 背景比较终局裁决。
    几何失败只返结构化理由（unknown/blocked + reason）；图像不可读属 I/O 故障
    抛 FileNotFoundError（当前帧由本任务刚拍出，读不到即通信/落盘异常）。
    """
    policy = policy or OriginInspectionPolicy()

    def result(verdict: _Verdict) -> OriginInspection:
        return OriginInspection(
            state=verdict.state,  # type: ignore[arg-type]
            image_path=verdict.image_path or current_image_path,
            capture_pose=capture_pose,
            geometry_fingerprint=geometry.fingerprint,
            reason=verdict.reason,
        )

    region = _restore_origin_region(reference=reference, capture_pose=capture_pose, geometry=geometry, policy=policy)

    current_img = cv2.imread(current_image_path)
    if current_img is None:
        raise FileNotFoundError(f"当前帧图像不可读: {current_image_path}")
    if not _polygon_vertices_in_image(region.outer_px, *current_img.shape[:2][::-1]):
        return result(_Verdict("unknown", "原位区域越出当前帧视野"))

    ref_background = _reference_band_background(
        reference=reference, region=region, waypoint=waypoint, detection=detection, policy=policy
    )
    if isinstance(ref_background, _Verdict):
        return result(ref_background)
    ref_med, ref_mad = ref_background

    occupation = _judge_candidate_occupation(
        reference=reference,
        region=region,
        current_img=current_img,
        capture_pose=capture_pose,
        geometry=geometry,
        waypoint=waypoint,
        detection=detection,
        policy=policy,
    )
    if occupation is not None:
        return result(occupation)
    return result(
        _judge_background(region=region, current_img=current_img, ref_med=ref_med, ref_mad=ref_mad, policy=policy)
    )


def inspect_carried_block(
    color: str,
    captures: tuple[CarriedObservationFrame, CarriedObservationFrame],
    *,
    geometry: TaskGeometry,
    detection: DetectionService,
    policy: CarriedInspectionPolicy | None = None,
) -> CarriedInspection:
    """携带块检查（issue #1813）：两观察帧纯图像解析（帧已拍好，不采图）。

    carried 假设：块随工具，同姿态横向平移下相对相机静止 → 两帧像素保持；
    台面假设：块世界固定 → 帧间像素按几何模型预测位移。两假设预测分离足够
    且观测贴近 carried 预测 → carried；观测贴近台面预测 → not_carried（块
    稳定在台面预测位置即放下位置证据，且两帧视野有效）；其余（分离不足/
    候选出视野/基线不足）→ unknown，绝不假确认。图像不可读属 I/O 故障抛出。
    """
    policy = policy or CarriedInspectionPolicy()
    frame_a, frame_b = captures
    image_paths = (frame_a.image_path, frame_b.image_path)

    def result(state: str, reason: str) -> CarriedInspection:
        return CarriedInspection(state=state, image_paths=image_paths, reason=reason)  # type: ignore[arg-type]

    baseline_m = hypot(frame_b.capture_pose.x - frame_a.capture_pose.x, frame_b.capture_pose.y - frame_a.capture_pose.y)
    if baseline_m < policy.min_baseline_m:
        return result("unknown", "两帧观察位基线不足（同位置不得区分携带/台面）")

    img_a = cv2.imread(frame_a.image_path)
    img_b = cv2.imread(frame_b.image_path)
    if img_a is None:
        raise FileNotFoundError(f"观察帧不可读: {frame_a.image_path}")
    if img_b is None:
        raise FileNotFoundError(f"观察帧不可读: {frame_b.image_path}")

    color_en = to_en(color)
    candidates_a = [c for c in detection.find_candidates(img_a, frame_a.waypoint) if c["guessed_color"] == color_en]
    candidates_b = [c for c in detection.find_candidates(img_b, frame_b.waypoint) if c["guessed_color"] == color_en]
    if not candidates_a or not candidates_b:
        return result("unknown", "相关视野未跟踪到本色候选（不得假确认）")

    model = geometry.model
    plane_z = geometry.contact_z(ObservationSurface.SOURCE_BLOCK)
    table_hit = False
    for cand_a in candidates_a:
        center_a = (float(cand_a["center_u"]), float(cand_a["center_v"]))
        world_x, world_y = model.transform(*center_a, capture_pose=frame_a.capture_pose, plane_touch_z=plane_z)
        table_pred_b = model.world_to_pixel(world_x, world_y, capture_pose=frame_b.capture_pose, plane_touch_z=plane_z)
        separation = hypot(center_a[0] - table_pred_b[0], center_a[1] - table_pred_b[1])
        if separation < policy.min_separation_px:
            continue  # 该候选位置上两假设区分度不足
        for cand_b in candidates_b:
            center_b = (float(cand_b["center_u"]), float(cand_b["center_v"]))
            carried_dist = hypot(center_b[0] - center_a[0], center_b[1] - center_a[1])
            table_dist = hypot(center_b[0] - table_pred_b[0], center_b[1] - table_pred_b[1])
            if carried_dist <= policy.noise_px and table_dist > policy.noise_px * 1.5:
                return result("carried", "候选像素随工具保持（台面预测显著偏离）")
            if table_dist <= policy.noise_px:
                table_hit = True
    if table_hit:
        return result("not_carried", "候选按几何模型随相机平移（台面位置证据，全部相关视野有效）")
    return result("unknown", "像素噪声与基线不足以区分携带/台面")


__all__ = [
    "CarriedInspection",
    "CarriedInspectionPolicy",
    "OriginInspection",
    "OriginInspectionPolicy",
    "inspect_carried_block",
    "inspect_source_origin",
]
