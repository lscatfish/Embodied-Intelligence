#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
颜色范围检测器
用于具身智能精密装配竞赛：给定场景照片，自动输出图像上半部分 6 种颜色
（红、橙、黄、绿、蓝、紫）的 RGB 范围，供 Visual Master 标定使用。

核心约束：
- 颜色区域块（图像上半部分）须满足面积一致性硬约束（±15%）。
- 颜色仅由图像自身 HSV 色调决定，不预设期望颜色，不引用外部 ground truth。

改进点：
- 通过 cv2.minAreaRect + 多边形 mask 支持旋转色块（替代轴对齐矩形）。
- 大核形态学闭运算，减少过曝/欠曝导致的空洞。
- 基于腐蚀后多边形 mask 采样纯像素，避免外圈灰环、阴影和背景污染。
- 主色调分类，不做回退修正。
- 大图降采样以加速处理。
"""

import os
import json
import cv2
import numpy as np
from typing import List, Dict, Tuple, Optional


class ColorRangeDetector:
    """颜色范围检测器，支持旋转色块。"""

    COLORS = ["red", "orange", "yellow", "green", "blue", "purple"]

    # 各颜色对应的绘制 BGR 值（用于画框/文字背景）
    COLOR_BGR = {
        "red": (0, 0, 255),
        "orange": (0, 128, 255),
        "yellow": (0, 255, 255),
        "green": (0, 255, 0),
        "blue": (255, 0, 0),
        "purple": (255, 0, 255),
    }

    # 色调范围（OpenCV H: 0-179），严格优先级：红 -> 橙 -> 黄 -> 绿 -> 蓝 -> 紫。
    # 边界适当放宽，避免低饱和/低曝光下误判。
    HUE_RANGES = {
        "red": [(0, 10), (170, 179)],
        "orange": (10, 25),
        "yellow": (25, 40),
        "green": (40, 90),
        "blue": (90, 125),
        "purple": (125, 170),
    }

    # 初始 HSV 分割范围（因逐图自适应，故放宽）
    COLOR_HSV_RANGES = {
        "red":    ([0, 50, 40], [12, 255, 255]),
        "red2":   ([165, 50, 40], [179, 255, 255]),
        "orange": ([11, 55, 50], [25, 255, 255]),
        "yellow": ([26, 25, 70], [40, 255, 255]),
        "green":  ([41, 18, 25], [90, 255, 255]),
        "blue":   ([91, 40, 40], [125, 255, 255]),
        "purple": ([126, 15, 15], [164, 255, 255]),
    }

    def __init__(
        self,
        area_tolerance: float = 0.15,
        region_split_ratio: float = 2.0 / 3.0,
        merge_distance: int = 50,
        rgb_margin: int = 10,
        morph_kernel: int = 11,
        max_long_edge: int = 1600,
        pure_erode_iters: int = 3,
    ):
        """
        参数：
            area_tolerance: 区域块面积一致性容差（默认 ±15%）。
            region_split_ratio: 仅处理 y 小于该比例的部分作为区域块。
            merge_distance: 同色相邻色块的合并距离。
            rgb_margin: RGB 范围输出时额外加的余量。
            morph_kernel: 形态学闭运算核大小。
            max_long_edge: 降采样长边上限；0 表示不降采样。
            pure_erode_iters: 纯像素采样 mask 的腐蚀次数。
        """
        self.area_tolerance = area_tolerance
        self.region_split_ratio = region_split_ratio
        self.merge_distance = merge_distance
        self.rgb_margin = rgb_margin
        self.morph_kernel = morph_kernel
        self.max_long_edge = max_long_edge
        self.pure_erode_iters = pure_erode_iters

    # ------------------------------------------------------------------
    # 图像读写
    # ------------------------------------------------------------------
    @staticmethod
    def read_image(path: str) -> Optional[np.ndarray]:
        """读取图像，支持非 ASCII 路径。"""
        if not os.path.exists(path):
            print(f"[ERROR] 文件不存在: {path}")
            return None
        data = np.fromfile(path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            print(f"[ERROR] 无法读取图像: {path}")
        return img

    @staticmethod
    def _downsample(image: np.ndarray, max_long_edge: int) -> np.ndarray:
        """降采样使长边 <= max_long_edge，已足够小则原样返回。"""
        if max_long_edge <= 0:
            return image
        h, w = image.shape[:2]
        long_edge = max(h, w)
        if long_edge <= max_long_edge:
            return image
        scale = max_long_edge / long_edge
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        return cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)

    # ------------------------------------------------------------------
    # 颜色分类
    # ------------------------------------------------------------------
    def classify_hue(self, h: int, s: int, v: int) -> Optional[str]:
        """将 HSV 色调分类为 6 种颜色之一（严格优先级）。"""
        if s < 10 or v < 15:
            return None
        for color in self.COLORS:
            rng = self.HUE_RANGES[color]
            if isinstance(rng, tuple):
                low, high = rng
                if low <= h <= high:
                    return color
            else:
                for low, high in rng:
                    if low <= h <= high:
                        return color
        return None

    # ------------------------------------------------------------------
    # 从二值 mask 提取旋转矩形
    # ------------------------------------------------------------------
    def _extract_rotated_box(self, mask: np.ndarray) -> Optional[Dict]:
        """给定二值 mask，找到最大外轮廓并计算最小外接旋转矩形。
        返回包含 box/angle/rect_w/rect_h/cx/cy/area/x/y/w/h（AABB 保留兼容）的字典，
        无轮廓时返回 None。
        """
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        cnt = max(contours, key=cv2.contourArea)
        if cv2.contourArea(cnt) < 1:
            return None
        rect = cv2.minAreaRect(cnt)  # ((cx, cy), (w, h), angle)
        box = np.intp(cv2.boxPoints(rect))  # 4 个顶点
        (cx, cy), (rw, rh), angle = rect
        x, y, w, h = cv2.boundingRect(box)
        # 多边形 mask 与原 mask 取交集（避免多边形超出实际色块）
        poly_mask = np.zeros(mask.shape, dtype=np.uint8)
        cv2.fillPoly(poly_mask, [box], 255)
        clipped = cv2.bitwise_and(poly_mask, mask)
        area = int(cv2.countNonZero(clipped))
        return {
            "box": box,
            "angle": float(angle),
            "rect_w": float(rw),
            "rect_h": float(rh),
            "cx": int(round(cx)),
            "cy": int(round(cy)),
            "x": int(x), "y": int(y), "w": int(w), "h": int(h),
            "area": area,
            "poly_mask": clipped,
        }

    # ------------------------------------------------------------------
    # 颜色分割与色块检测
    # ------------------------------------------------------------------
    def detect_color_blobs(self, image: np.ndarray) -> List[Dict]:
        """检测图像上半部分的颜色区域块。"""
        h, w = image.shape[:2]
        split_y = int(h * self.region_split_ratio)
        region_image = image[:split_y, :]
        region_hsv = cv2.cvtColor(cv2.GaussianBlur(region_image, (5, 5), 0),
                                  cv2.COLOR_BGR2HSV)

        full_mask = np.zeros((split_y, w), dtype=np.uint8)
        for color in self.COLORS:
            if color == "red":
                lower1 = np.array(self.COLOR_HSV_RANGES["red"][0])
                upper1 = np.array(self.COLOR_HSV_RANGES["red"][1])
                lower2 = np.array(self.COLOR_HSV_RANGES["red2"][0])
                upper2 = np.array(self.COLOR_HSV_RANGES["red2"][1])
                mask = cv2.inRange(region_hsv, lower1, upper1) | \
                       cv2.inRange(region_hsv, lower2, upper2)
            else:
                lower = np.array(self.COLOR_HSV_RANGES[color][0])
                upper = np.array(self.COLOR_HSV_RANGES[color][1])
                mask = cv2.inRange(region_hsv, lower, upper)
            full_mask = cv2.bitwise_or(full_mask, mask)

        # 形态学：大核闭运算填洞，再开运算去噪
        kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (self.morph_kernel, self.morph_kernel))
        full_mask = cv2.morphologyEx(full_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        full_mask = cv2.morphologyEx(full_mask, cv2.MORPH_OPEN, kernel, iterations=1)

        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
            full_mask, connectivity=8)

        blobs = []
        for i in range(1, num_labels):
            _, _, _, _, area = stats[i]
            if area < 100:
                continue
            mask_i = (labels == i).astype(np.uint8) * 255
            rot = self._extract_rotated_box(mask_i)
            if rot is None:
                continue
            mean_bgr = cv2.mean(region_image, mask=rot["poly_mask"])[:3]
            mean_hsv = cv2.mean(region_hsv, mask=rot["poly_mask"])[:3]
            color = self.classify_hue(int(mean_hsv[0]), int(mean_hsv[1]),
                                      int(mean_hsv[2]))
            if color is None:
                continue
            blobs.append({
                "id": i,
                "x": rot["x"], "y": rot["y"], "w": rot["w"], "h": rot["h"],
                "cx": rot["cx"], "cy": rot["cy"],
                "area": rot["area"],
                "mean_bgr": [int(v) for v in mean_bgr],
                "mean_hsv": [int(v) for v in mean_hsv],
                "color": color,
                "mask": rot["poly_mask"],
                "box": rot["box"],
                "angle": rot["angle"],
                "rect_w": rot["rect_w"],
                "rect_h": rot["rect_h"],
                "kept": True,
                "pure_mean_bgr": None,
            })

        blobs = self._merge_nearby_blobs(blobs)
        return blobs

    def _merge_nearby_blobs(self, blobs: List[Dict]) -> List[Dict]:
        """合并中心距离小于 merge_distance 的同色色块。"""
        merged = []
        used = set()
        for i, b1 in enumerate(blobs):
            if i in used:
                continue
            group = [b1]
            used.add(i)
            for j, b2 in enumerate(blobs):
                if j in used or b1["color"] != b2["color"]:
                    continue
                dist = np.hypot(b1["cx"] - b2["cx"], b1["cy"] - b2["cy"])
                if dist < self.merge_distance:
                    group.append(b2)
                    used.add(j)
            if len(group) == 1:
                merged.append(b1)
            else:
                total_mask = np.zeros_like(b1["mask"])
                total_area = 0
                sum_bgr = np.zeros(3)
                sum_hsv = np.zeros(3)
                for b in group:
                    total_mask = cv2.bitwise_or(total_mask, b["mask"])
                    total_area += b["area"]
                    sum_bgr += np.array(b["mean_bgr"]) * b["area"]
                    sum_hsv += np.array(b["mean_hsv"]) * b["area"]
                rot = self._extract_rotated_box(total_mask)
                if rot is None:
                    # 回退：保留 b1 信息，使用合并后的 mask
                    moments = cv2.moments(total_mask)
                    cx = int(moments["m10"] / moments["m00"]) if moments["m00"] > 0 else b1["cx"]
                    cy = int(moments["m01"] / moments["m00"]) if moments["m00"] > 0 else b1["cy"]
                    mean_bgr = (sum_bgr / max(total_area, 1)).astype(int)
                    mean_hsv = (sum_hsv / max(total_area, 1)).astype(int)
                    merged.append({
                        "id": b1["id"],
                        "x": b1["x"], "y": b1["y"], "w": b1["w"], "h": b1["h"],
                        "cx": cx, "cy": cy,
                        "area": int(total_area),
                        "mean_bgr": mean_bgr.tolist(),
                        "mean_hsv": mean_hsv.tolist(),
                        "color": b1["color"],  # 修复：原代码引用了未定义的 color
                        "mask": total_mask,
                        "box": b1["box"],
                        "angle": b1["angle"],
                        "rect_w": b1["rect_w"],
                        "rect_h": b1["rect_h"],
                        "kept": True,
                        "pure_mean_bgr": None,
                    })
                    continue
                mean_bgr = (sum_bgr / max(total_area, 1)).astype(int)
                mean_hsv = (sum_hsv / max(total_area, 1)).astype(int)
                merged.append({
                    "id": b1["id"],
                    "x": rot["x"], "y": rot["y"], "w": rot["w"], "h": rot["h"],
                    "cx": rot["cx"], "cy": rot["cy"],
                    "area": rot["area"],
                    "mean_bgr": mean_bgr.tolist(),
                    "mean_hsv": mean_hsv.tolist(),
                    "color": b1["color"],  # 修复：原代码引用了未定义的 color
                    "mask": rot["poly_mask"],
                    "box": rot["box"],
                    "angle": rot["angle"],
                    "rect_w": rot["rect_w"],
                    "rect_h": rot["rect_h"],
                    "kept": True,
                    "pure_mean_bgr": None,
                })
        return merged

    # ------------------------------------------------------------------
    # 面积硬约束
    # ------------------------------------------------------------------
    def filter_region_blobs_by_area(self, blobs: List[Dict]) -> Tuple[List[Dict], Dict]:
        """对区域块施加面积硬约束。"""
        if len(blobs) < 2:
            stats = {
                "ref_area": None,
                "tolerance": self.area_tolerance,
                "region_count_before": len(blobs),
                "region_count_after": len(blobs),
                "removed_count": 0,
                "missing_colors": [],
            }
            return blobs, stats

        areas = np.array([b["area"] for b in blobs], dtype=np.float32)

        # 以直方图峰值作为参考面积
        n_bins = max(5, min(15, len(areas) // 2))
        hist, bin_edges = np.histogram(areas, bins=n_bins)
        peak_idx = int(np.argmax(hist))
        ref_area = (bin_edges[peak_idx] + bin_edges[peak_idx + 1]) / 2

        lower = ref_area * (1 - self.area_tolerance)
        upper = ref_area * (1 + self.area_tolerance)

        for b in blobs:
            b["kept"] = bool(lower <= b["area"] <= upper)

        stats = {
            "ref_area": float(ref_area),
            "tolerance": self.area_tolerance,
            "lower": float(lower),
            "upper": float(upper),
            "region_count_before": len(blobs),
            "region_count_after": sum(1 for b in blobs if b["kept"]),
            "removed_count": sum(1 for b in blobs if not b["kept"]),
        }
        return blobs, stats

    # ------------------------------------------------------------------
    # 纯像素采样（旋转 mask + 腐蚀）
    # ------------------------------------------------------------------
    def sample_pure_pixels(self, image: np.ndarray, blob: Dict) -> np.ndarray:
        """从色块腐蚀后的多边形 mask 中采样纯像素。"""
        mask = blob.get("mask")
        if mask is None or cv2.countNonZero(mask) == 0:
            return np.array([])
        kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (self.morph_kernel, self.morph_kernel))
        eroded = cv2.erode(mask, kernel, iterations=self.pure_erode_iters)
        if cv2.countNonZero(eroded) == 0:
            # 腐蚀把所有像素都吃掉了（极小色块），回退到原 mask
            eroded = mask
        h_img, w_img = image.shape[:2]
        # mask 可能来自上半区域裁剪，需对齐尺寸
        mh, mw = eroded.shape
        if mh != h_img or mw != w_img:
            # 填充/裁剪到图像尺寸
            full = np.zeros((h_img, w_img), dtype=np.uint8)
            hh = min(mh, h_img)
            ww = min(mw, w_img)
            full[:hh, :ww] = eroded[:hh, :ww]
            eroded = full
        pixels = image[eroded > 0]
        if pixels.size == 0:
            return np.array([])
        return pixels.reshape(-1, 3)

    def compute_pure_mean_bgr(self, image: np.ndarray, blob: Dict) -> Optional[List[int]]:
        """计算纯像素的 BGR 均值；无纯像素时返回 None。"""
        pixels = self.sample_pure_pixels(image, blob)
        if len(pixels) == 0:
            return None
        mean = pixels.mean(axis=0).astype(int)
        return [int(v) for v in mean]

    # ------------------------------------------------------------------
    # 按主色调分类
    # ------------------------------------------------------------------
    def classify_blobs_by_color(self, image: np.ndarray, blobs: List[Dict]) -> List[Dict]:
        """根据纯像素的主色调对每个保留色块进行分类。"""
        kept_blobs = [b for b in blobs if b["kept"]]

        for b in kept_blobs:
            b["pure_mean_bgr"] = self.compute_pure_mean_bgr(image, b)
            h = self._compute_dominant_hue(image, b)
            if h is not None:
                pure = self.sample_pure_pixels(image, b)
                if len(pure) > 0:
                    hsv = cv2.cvtColor(pure.reshape(-1, 1, 3),
                                       cv2.COLOR_BGR2HSV).reshape(-1, 3)
                    s, v = int(hsv[:, 1].mean()), int(hsv[:, 2].mean())
                    color = self.classify_hue(h, s, v)
                else:
                    color = None
            else:
                color = None
            b["color"] = color

        return blobs

    def _compute_dominant_hue(self, image: np.ndarray, blob: Dict) -> Optional[int]:
        """从色块纯像素中计算主色调。"""
        pure = self.sample_pure_pixels(image, blob)
        if len(pure) == 0:
            return None
        hsv = cv2.cvtColor(pure.reshape(-1, 1, 3),
                           cv2.COLOR_BGR2HSV).reshape(-1, 3)
        valid = hsv[:, 1] >= 15
        hues = hsv[:, 0][valid]
        if len(hues) == 0:
            return None
        hist = np.bincount(hues.astype(int), minlength=180)
        return int(np.argmax(hist))

    # ------------------------------------------------------------------
    # RGB 范围计算
    # ------------------------------------------------------------------
    def compute_color_ranges(self, image: np.ndarray, blobs: List[Dict]) -> Dict[str, Dict]:
        """从有效区域块计算每种颜色的 RGB 范围；无有效像素时不回退全范围。"""
        color_pixels = {c: [] for c in self.COLORS}

        for b in blobs:
            if not b["kept"]:
                continue
            color = b.get("color")
            if color is None or color not in self.COLORS:
                continue
            pixels = self.sample_pure_pixels(image, b)
            if len(pixels) > 0:
                color_pixels[color].append(pixels)

        result = {}
        for color in self.COLORS:
            if not color_pixels[color]:
                result[color] = {
                    "rgb_min": None,
                    "rgb_max": None,
                    "rgb_mean": None,
                    "count": 0,
                }
                continue
            all_pixels = np.vstack(color_pixels[color])
            rgb = all_pixels[:, ::-1].astype(np.int32)
            min_vals = np.clip(rgb.min(axis=0) - self.rgb_margin, 0, 255).astype(int)
            max_vals = np.clip(rgb.max(axis=0) + self.rgb_margin, 0, 255).astype(int)
            mean_vals = rgb.mean(axis=0).astype(int)
            result[color] = {
                "rgb_min": min_vals.tolist(),
                "rgb_max": max_vals.tolist(),
                "rgb_mean": mean_vals.tolist(),
                "count": int(len(rgb)),
            }
        return result

    # ------------------------------------------------------------------
    # 可视化（英文标签，旋转框）
    # ------------------------------------------------------------------
    def draw_visualization(self, image: np.ndarray, blobs: List[Dict]) -> np.ndarray:
        """绘制检测结果：为保留色块画旋转框和英文标签。
        注意：cv2.putText 不支持中文字符，故标签使用英文。
        """
        vis = image.copy()
        h, w = vis.shape[:2]
        overlay = vis.copy()
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = max(0.5, min(h, w) / 1600.0)
        thickness = max(1, int(font_scale * 2))

        for b in blobs:
            box = b.get("box")
            if box is None:
                continue
            box_pts = box.reshape(-1, 1, 2)

            if not b["kept"]:
                cv2.polylines(vis, [box_pts], True, (0, 0, 255), thickness)
                # 画对角叉标记被剔除的色块
                p0, p2 = tuple(box[0]), tuple(box[2])
                p1, p3 = tuple(box[1]), tuple(box[3])
                cv2.line(vis, p0, p2, (0, 0, 255), thickness)
                cv2.line(vis, p1, p3, (0, 0, 255), thickness)
                continue

            color = b["color"]
            box_color = self.COLOR_BGR.get(color, (0, 255, 255))
            label = str(color) if color else "unknown"

            # 半透明填充
            cv2.fillPoly(overlay, [box_pts], box_color)
            # 旋转框轮廓
            cv2.polylines(vis, [box_pts], True, box_color, max(2, thickness))

            # 中心十字
            cx, cy = b["cx"], b["cy"]
            size = 12
            cv2.line(vis, (cx - size, cy), (cx + size, cy), (255, 255, 255), 3)
            cv2.line(vis, (cx, cy - size), (cx, cy + size), (255, 255, 255), 3)
            cv2.line(vis, (cx - size, cy), (cx + size, cy), (0, 0, 0), 1)
            cv2.line(vis, (cx, cy - size), (cx, cy + size), (0, 0, 0), 1)

            # 英文标签（带背景框）
            (tw, th), baseline = cv2.getTextSize(
                label, font, font_scale, max(1, thickness - 1))
            tx = max(5, b["x"])
            ty = max(th + 4, b["y"] - 4)
            cv2.rectangle(vis, (tx, ty - th - 4),
                          (tx + tw + 6, ty + baseline), (0, 0, 0), -1)
            cv2.putText(vis, label, (tx + 3, ty),
                        font, font_scale, box_color, max(1, thickness - 1),
                        cv2.LINE_AA)

        cv2.addWeighted(overlay, 0.3, vis, 0.7, 0, vis)

        # 图例（右上角）
        legend_w = 220
        legend_x = w - legend_w
        legend_y = 35
        line_h = int(30 * font_scale * 2) + 10
        panel_h = 50 + len(self.COLORS) * line_h
        cv2.rectangle(vis, (legend_x - 15, legend_y - 30),
                      (w - 10, legend_y + panel_h), (0, 0, 0), -1)
        cv2.putText(vis, "Color Legend", (legend_x, legend_y),
                    font, font_scale * 1.1, (255, 255, 255),
                    max(1, thickness - 1), cv2.LINE_AA)
        for i, c in enumerate(self.COLORS):
            y = legend_y + 40 + i * line_h
            swatch = int(24 * font_scale * 1.5)
            cv2.rectangle(vis, (legend_x, y - swatch // 2),
                          (legend_x + swatch, y + swatch // 2),
                          self.COLOR_BGR[c], -1)
            cv2.putText(vis, c, (legend_x + swatch + 10, y + 6),
                        font, font_scale, (255, 255, 255),
                        max(1, thickness - 1), cv2.LINE_AA)

        return vis

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def detect(self, image_path: str, output_dir: Optional[str] = None) -> Dict:
        """对单张图执行完整检测流程。"""
        img = self.read_image(image_path)
        if img is None:
            return {}

        # 降采样以提升性能
        if self.max_long_edge > 0:
            img = self._downsample(img, self.max_long_edge)

        img_h, img_w = img.shape[:2]
        blobs = self.detect_color_blobs(img)
        blobs, area_stats = self.filter_region_blobs_by_area(blobs)
        blobs = self.classify_blobs_by_color(img, blobs)

        # 根据最终分类结果重算缺失颜色
        kept_colors = {b["color"] for b in blobs if b["kept"]}
        area_stats["missing_colors"] = [c for c in self.COLORS
                                        if c not in kept_colors]

        color_ranges = self.compute_color_ranges(img, blobs)

        result = {
            "image_path": os.path.basename(image_path),  # 仅存文件名，不写死绝对路径
            "image_size": [img_w, img_h],
            "area_stats": area_stats,
            "color_ranges": color_ranges,
            "blobs": [
                {
                    "id": b["id"],
                    "x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"],
                    "cx": b["cx"], "cy": b["cy"],
                    "area": b["area"],
                    "angle": b.get("angle"),
                    "rect_w": b.get("rect_w"),
                    "rect_h": b.get("rect_h"),
                    "color": b["color"], "kept": bool(b["kept"]),
                    "mean_bgr": b["mean_bgr"], "mean_hsv": b["mean_hsv"],
                    "pure_mean_bgr": b["pure_mean_bgr"],
                }
                for b in blobs
            ],
        }

        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
            base_name = os.path.splitext(os.path.basename(image_path))[0]
            vis = self.draw_visualization(img, blobs)
            out_img_path = os.path.join(output_dir, f"{base_name}_result.jpg")
            cv2.imencode(".jpg", vis)[1].tofile(out_img_path)
            out_json_path = os.path.join(output_dir, f"{base_name}_colors.json")
            with open(out_json_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            print(f"[INFO] 已保存: {out_img_path}, {out_json_path}")

        return result


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法: python color_range_detector.py <图像路径> [输出目录]")
        sys.exit(1)
    img_path = sys.argv[1]
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "results"
    detector = ColorRangeDetector()
    result = detector.detect(img_path, out_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
