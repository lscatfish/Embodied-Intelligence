#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
颜色范围检测器（Color Range Detector）
用于具身智能精密装配比赛：输入一张现场图片，自动输出 6 种颜色
（红、橙、黄、绿、蓝、紫）的 RGB 范围，用于 Visual Master 标定。

核心约束：
- 颜色区域块（画面上半部分）必须满足面积一致性硬约束（±15%）。
- 不使用预训练模型，对每张图片自适应。
- 颜色仅由图像本身的 HSV 色相确定，不依赖任何预定义期望颜色或外部真值。

改进点：
- 形态学闭运算核加大，减少过曝/欠曝造成的空洞。
- 采样 blob 中心纯像素，避免外圈灰环、阴影和背景污染。
- 基于主导色相直接分类，无兜底校正。
"""

import os
import json
import cv2
import numpy as np
from typing import List, Dict, Tuple, Optional
from PIL import Image, ImageDraw, ImageFont


class ColorRangeDetector:
    """颜色范围检测器。"""

    COLORS = ["red", "orange", "yellow", "green", "blue", "purple"]

    COLOR_NAMES_CN = {
        "red": "红",
        "orange": "橙",
        "yellow": "黄",
        "green": "绿",
        "blue": "蓝",
        "purple": "紫",
    }

    # 每种颜色对应的显示 BGR（用于画框/文字背景）
    COLOR_BGR = {
        "red": (0, 0, 255),
        "orange": (0, 128, 255),
        "yellow": (0, 255, 255),
        "green": (0, 255, 0),
        "blue": (255, 0, 0),
        "purple": (255, 0, 255),
    }


    # 色相范围（OpenCV H: 0-179），严格优先顺序：红 -> 橙 -> 黄 -> 绿 -> 蓝 -> 紫
    # 边界适当放宽，避免低饱和/低曝光下颜色被错分
    HUE_RANGES = {
        "red": [(0, 10), (170, 179)],
        "orange": (10, 25),
        "yellow": (25, 40),
        "green": (40, 90),
        "blue": (90, 125),
        "purple": (125, 170),
    }

    # 初步 HSV 分割范围（每张图自适应，所以放宽）
    COLOR_HSV_RANGES = {
        "red":    ([0, 50, 40], [12, 255, 255]),
        "red2":   ([165, 50, 40], [179, 255, 255]),
        "orange": ([11, 55, 50], [25, 255, 255]),
        "yellow": ([26, 25, 70], [40, 255, 255]),  # 黄色过曝时饱和度低，S 阈值放低
        "green":  ([41, 18, 25], [90, 255, 255]),   # 绿色区域块可能饱和度低
        "blue":   ([91, 40, 40], [125, 255, 255]),
        "purple": ([126, 15, 15], [164, 255, 255]),  # 低曝光紫区域很暗，降低 S/V 阈值
    }

    def __init__(
        self,
        area_tolerance: float = 0.15,
        region_split_ratio: float = 2.0 / 3.0,
        merge_distance: int = 50,
        rgb_margin: int = 10,
        morph_kernel: int = 11,
    ):
        """
        Args:
            area_tolerance: 区域块面积一致性容差（默认 ±15%）。
            region_split_ratio: 只处理 y 坐标以上部分作为区域块。
            merge_distance: 合并同一颜色近距离 blob 的距离。
            rgb_margin: 输出 RGB 范围时扩展的边距。
            morph_kernel: 形态学闭运算核大小。
        """
        self.area_tolerance = area_tolerance
        self.region_split_ratio = region_split_ratio
        self.merge_distance = merge_distance
        self.rgb_margin = rgb_margin
        self.morph_kernel = morph_kernel

    # ------------------------------------------------------------------
    # 图像 IO
    # ------------------------------------------------------------------
    @staticmethod
    def read_image(path: str) -> Optional[np.ndarray]:
        """读取图片，兼容中文路径。"""
        if not os.path.exists(path):
            print(f"[ERROR] 文件不存在: {path}")
            return None
        data = np.fromfile(path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            print(f"[ERROR] 无法读取图片: {path}")
        return img

    # ------------------------------------------------------------------
    # 颜色分类
    # ------------------------------------------------------------------
    def classify_hue(self, h: int, s: int, v: int) -> Optional[str]:
        """根据 HSV 色相严格分类到 6 种颜色。"""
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
    # 颜色分割与 blob 检测
    # ------------------------------------------------------------------
    def detect_color_blobs(self, image: np.ndarray) -> List[Dict]:
        """检测图像上半部分的颜色区域块。"""
        h, w = image.shape[:2]
        split_y = int(h * self.region_split_ratio)
        region_image = image[:split_y, :]
        region_hsv = cv2.cvtColor(cv2.GaussianBlur(region_image, (5, 5), 0), cv2.COLOR_BGR2HSV)

        full_mask = np.zeros((split_y, w), dtype=np.uint8)
        for color in self.COLORS:
            if color == "red":
                lower1 = np.array(self.COLOR_HSV_RANGES["red"][0])
                upper1 = np.array(self.COLOR_HSV_RANGES["red"][1])
                lower2 = np.array(self.COLOR_HSV_RANGES["red2"][0])
                upper2 = np.array(self.COLOR_HSV_RANGES["red2"][1])
                mask = cv2.inRange(region_hsv, lower1, upper1) | cv2.inRange(region_hsv, lower2, upper2)
            else:
                lower = np.array(self.COLOR_HSV_RANGES[color][0])
                upper = np.array(self.COLOR_HSV_RANGES[color][1])
                mask = cv2.inRange(region_hsv, lower, upper)
            full_mask = cv2.bitwise_or(full_mask, mask)

        # 形态学处理：大核闭运算填洞，再开运算去噪点
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (self.morph_kernel, self.morph_kernel))
        full_mask = cv2.morphologyEx(full_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        full_mask = cv2.morphologyEx(full_mask, cv2.MORPH_OPEN, kernel, iterations=1)

        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(full_mask, connectivity=8)

        blobs = []
        for i in range(1, num_labels):
            x, y, bw, bh, area = stats[i]
            if area < 100:
                continue
            cx, cy = centroids[i]
            mask_i = (labels == i).astype(np.uint8)
            mean_bgr = cv2.mean(region_image, mask=mask_i)[:3]
            mean_hsv = cv2.mean(region_hsv, mask=mask_i)[:3]
            color = self.classify_hue(int(mean_hsv[0]), int(mean_hsv[1]), int(mean_hsv[2]))
            if color is None:
                continue
            blobs.append({
                "id": i,
                "x": int(x), "y": int(y), "w": int(bw), "h": int(bh),
                "cx": int(cx), "cy": int(cy),
                "area": int(area),
                "mean_bgr": [int(v) for v in mean_bgr],
                "mean_hsv": [int(v) for v in mean_hsv],
                "color": color,
                "mask": mask_i,
                "kept": True,
                "pure_mean_bgr": None,
            })

        blobs = self._merge_nearby_blobs(blobs)
        return blobs



    def _merge_nearby_blobs(self, blobs: List[Dict]) -> List[Dict]:
        """合并同一颜色且中心距离小于 merge_distance 的 blob。"""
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
                x, y, bw, bh = cv2.boundingRect(total_mask)
                moments = cv2.moments(total_mask)
                cx = int(moments["m10"] / moments["m00"]) if moments["m00"] > 0 else x + bw // 2
                cy = int(moments["m01"] / moments["m00"]) if moments["m00"] > 0 else y + bh // 2
                mean_bgr = (sum_bgr / total_area).astype(int)
                mean_hsv = (sum_hsv / total_area).astype(int)
                merged.append({
                    "id": b1["id"],
                    "x": int(x), "y": int(y), "w": int(bw), "h": int(bh),
                    "cx": cx, "cy": cy,
                    "area": int(total_area),
                    "mean_bgr": mean_bgr.tolist(),
                    "mean_hsv": mean_hsv.tolist(),
                    "color": b1["color"],
                    "mask": total_mask,
                    "kept": True,
                    "pure_mean_bgr": None,
                })
        return merged

    # ------------------------------------------------------------------
    # 区域块面积硬约束
    # ------------------------------------------------------------------
    def filter_region_blobs_by_area(self, blobs: List[Dict]) -> Tuple[List[Dict], Dict]:
        """对区域块应用面积硬约束。"""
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

        # 直方图峰值作为参考面积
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
    # 纯像素采样
    # ------------------------------------------------------------------
    def sample_pure_pixels(self, image: np.ndarray, blob: Dict) -> np.ndarray:
        """从 blob 中心 1/3 区域采样像素，避免外圈灰环和阴影干扰。"""
        h, w = image.shape[:2]
        cx, cy = blob["cx"], blob["cy"]
        bw, bh = blob["w"], blob["h"]
        half_w = max(2, bw // 6)
        half_h = max(2, bh // 6)
        x1 = max(0, cx - half_w)
        y1 = max(0, cy - half_h)
        x2 = min(w, cx + half_w)
        y2 = min(h, cy + half_h)
        roi = image[y1:y2, x1:x2]
        if roi.size == 0:
            return np.array([])
        return roi.reshape(-1, 3)

    def compute_pure_mean_bgr(self, image: np.ndarray, blob: Dict) -> Optional[List[int]]:
        """计算 blob 中心纯像素的平均 BGR；若无纯像素则返回 None。"""
        pixels = self.sample_pure_pixels(image, blob)
        if len(pixels) == 0:
            return None
        mean = pixels.mean(axis=0).astype(int)
        return [int(v) for v in mean]



    # ------------------------------------------------------------------
    # 颜色分类：基于每个 blob 的主导色相
    # ------------------------------------------------------------------
    def classify_blobs_by_color(self, image: np.ndarray, blobs: List[Dict]) -> List[Dict]:
        """对每个 blob 根据其中心纯像素的主导色相确定颜色；
        若无法确定颜色，则保持为 None，由上层决定是否报错。"""
        kept_blobs = [b for b in blobs if b["kept"]]

        for b in kept_blobs:
            b["pure_mean_bgr"] = self.compute_pure_mean_bgr(image, b)
            h = self._compute_dominant_hue(image, b)
            if h is not None:
                pure = self.sample_pure_pixels(image, b)
                if len(pure) > 0:
                    hsv = cv2.cvtColor(pure.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
                    s, v = int(hsv[:, 1].mean()), int(hsv[:, 2].mean())
                    color = self.classify_hue(h, s, v)
                else:
                    color = None
            else:
                color = None
            b["color"] = color

        return blobs

    def _compute_dominant_hue(self, image: np.ndarray, blob: Dict) -> Optional[int]:
        """从 blob 中心纯像素中计算主导色相。"""
        pure = self.sample_pure_pixels(image, blob)
        if len(pure) == 0:
            return None
        hsv = cv2.cvtColor(pure.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
        valid = hsv[:, 1] >= 15  # 过滤低饱和
        hues = hsv[:, 0][valid]
        if len(hues) == 0:
            return None
        hist = np.bincount(hues.astype(int), minlength=180)
        return int(np.argmax(hist))

    # ------------------------------------------------------------------
    # RGB 范围计算
    # ------------------------------------------------------------------
    def compute_color_ranges(self, image: np.ndarray, blobs: List[Dict]) -> Dict[str, Dict]:
        """根据有效区域块计算每种颜色的 RGB 范围；无有效像素时不返回全范围兜底。"""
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
    # 可视化
    # ------------------------------------------------------------------
    def _find_chinese_font(self) -> Optional[str]:
        """尝试找到系统中的中文字体。"""
        candidates = [
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\msyh.ttf",
            r"C:\Windows\Fonts\simsun.ttc",
            r"C:\Windows\Fonts\simsun.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/System/Library/PingFang.ttc",
        ]
        for c in candidates:
            if os.path.exists(c):
                return c
        raise RuntimeError("未找到中文字体，无法绘制中文标签。")



    def _get_text_size_cn(self, text: str, font_size: int = 20) -> Tuple[int, int]:
        """使用 PIL 中文字体测量文本尺寸。"""
        font_path = self._find_chinese_font()
        font = ImageFont.truetype(font_path, font_size)
        bbox = font.getbbox(text)
        return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])

    def _put_text_cn(self, image: np.ndarray, text: str, pos: Tuple[int, int],
                     color: Tuple[int, int, int], font_size: int = 20) -> np.ndarray:
        """使用 PIL 绘制中文+英文文本。"""
        font_path = self._find_chinese_font()
        font = ImageFont.truetype(font_path, font_size)
        img_pil = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(img_pil)
        draw.text(pos, text, font=font, fill=color[::-1])  # RGB
        return cv2.cvtColor(np.array(img_pil), cv2.COLOR_RGB2BGR)

    def draw_visualization(self, image: np.ndarray, blobs: List[Dict]) -> np.ndarray:
        """绘制检测结果：框选所有保留的区域块，用中文+英文标注颜色。"""
        vis = image.copy()
        h, w = vis.shape[:2]
        overlay = vis.copy()

        for b in blobs:
            if not b["kept"]:
                cv2.rectangle(vis, (b["x"], b["y"]), (b["x"] + b["w"], b["y"] + b["h"]), (0, 0, 255), 2)
                cv2.line(vis, (b["x"], b["y"]), (b["x"] + b["w"], b["y"] + b["h"]), (0, 0, 255), 2)
                cv2.line(vis, (b["x"] + b["w"], b["y"]), (b["x"], b["y"] + b["h"]), (0, 0, 255), 2)
                continue

            color = b["color"]
            box_color = self.COLOR_BGR.get(color, (0, 255, 255))
            cn = self.COLOR_NAMES_CN.get(color, color)
            label = f"{cn} ({color})"

            x1, y1 = b["x"], b["y"]
            x2, y2 = x1 + b["w"], y1 + b["h"]
            cx, cy = b["cx"], b["cy"]

            cv2.rectangle(overlay, (x1, y1), (x2, y2), box_color, -1)
            cv2.rectangle(vis, (x1, y1), (x2, y2), box_color, 4)

            # 中心十字
            size = 12
            cv2.line(vis, (cx - size, cy), (cx + size, cy), (255, 255, 255), 3)
            cv2.line(vis, (cx, cy - size), (cx, cy + size), (255, 255, 255), 3)
            cv2.line(vis, (cx - size, cy), (cx + size, cy), (0, 0, 0), 1)
            cv2.line(vis, (cx, cy - size), (cx, cy + size), (0, 0, 0), 1)

            # 文字标签（带背景，使用 PIL 中文绘制）
            font_size = 20
            tw, th = self._get_text_size_cn(label, font_size=font_size)
            tx = max(5, x1)
            ty = max(th + 4, y1 - 4)
            cv2.rectangle(vis, (tx, ty - th - 4), (tx + tw + 6, ty + 4), (0, 0, 0), -1)
            vis = self._put_text_cn(vis, label, (tx + 3, ty), box_color, font_size=font_size)

        cv2.addWeighted(overlay, 0.3, vis, 0.7, 0, vis)

        # 右下角图例
        legend_x = w - 300
        legend_y = 35
        panel_h = 40 + len(self.COLORS) * 35
        cv2.rectangle(vis, (legend_x - 15, legend_y - 30), (w - 10, legend_y + panel_h), (0, 0, 0), -1)
        vis = self._put_text_cn(vis, "颜色图例", (legend_x, legend_y), (255, 255, 255), font_size=22)
        for i, c in enumerate(self.COLORS):
            y = legend_y + 40 + i * 35
            cv2.rectangle(vis, (legend_x, y - 12), (legend_x + 24, y + 12), self.COLOR_BGR[c], -1)
            vis = self._put_text_cn(vis, f"{self.COLOR_NAMES_CN[c]} ({c})", (legend_x + 35, y + 6), (255, 255, 255), font_size=18)

        return vis

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def detect(self, image_path: str, output_dir: Optional[str] = None) -> Dict:
        """对单张图片执行完整检测。"""
        img = self.read_image(image_path)
        if img is None:
            return {}

        img_h, img_w = img.shape[:2]
        blobs = self.detect_color_blobs(img)
        blobs, area_stats = self.filter_region_blobs_by_area(blobs)
        blobs = self.classify_blobs_by_color(img, blobs)

        # 重新计算缺失颜色（基于最终颜色分类）
        kept_colors = {b["color"] for b in blobs if b["kept"]}
        area_stats["missing_colors"] = [c for c in self.COLORS if c not in kept_colors]

        color_ranges = self.compute_color_ranges(img, blobs)

        result = {
            "image_path": image_path,
            "image_size": [img_w, img_h],
            "area_stats": area_stats,
            "color_ranges": color_ranges,
            "blobs": [
                {
                    "id": b["id"],
                    "x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"],
                    "cx": b["cx"], "cy": b["cy"],
                    "area": b["area"],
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
        print("用法: python color_range_detector.py <图片路径> [输出目录]")
        sys.exit(1)
    img_path = sys.argv[1]
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "results"
    detector = ColorRangeDetector()
    result = detector.detect(img_path, out_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
