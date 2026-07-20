#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量测试脚本：对 dataset/ 下所有图像执行颜色区域块检测，
并将 RGB 范围汇总写入 summary.json。"""

import os
import json
import cv2
from color_range_detector import ColorRangeDetector


def sort_blobs(blobs, img_h=None):
    """按空间位置排序：先按 y 所在行分桶，行内再按 x 排序。
    行高根据图像高度自适应（未知时默认 200）。"""
    subset = [b for b in blobs if b["kept"]]
    row_h = max(50, img_h // 3) if img_h else 200
    subset.sort(key=lambda b: (b["cy"] // row_h, b["cx"]))
    return subset


def collect_images(data_dir: str) -> list:
    """收集 data_dir 下所有图像路径（jpg/jpeg/png），按文件名排序。"""
    images = []
    for f in os.listdir(data_dir):
        ext = os.path.splitext(f)[1].lower()
        if ext in (".jpg", ".jpeg", ".png"):
            images.append(os.path.join(data_dir, f))
    images.sort()
    return images


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base_dir, "dataset")
    os.makedirs(data_dir, exist_ok=True)
    output_dir = os.path.join(base_dir, "results")
    os.makedirs(output_dir, exist_ok=True)

    image_paths = collect_images(data_dir)
    if not image_paths:
        print(f"[ERROR] {data_dir} 中未找到图像，请放入照片后重试。")
        return

    detector = ColorRangeDetector(
        area_tolerance=0.15,
        region_split_ratio=2/3,
        merge_distance=50,
        rgb_margin=10,
        morph_kernel=11,
        max_long_edge=1600,
    )

    summary = {}
    for path in image_paths:
        print(f"\n[INFO] 正在处理: {os.path.basename(path)}")
        result = detector.detect(path, output_dir)
        if not result:
            continue

        key = os.path.basename(path)
        img_w, img_h = result["image_size"]
        regions = sort_blobs(result["blobs"], img_h=img_h)
        print(f"  图像尺寸: {result['image_size']}")
        print(f"  参考面积: {result['area_stats']['ref_area']}")
        print(f"  保留/总数: {result['area_stats']['region_count_after']}/"
              f"{result['area_stats']['region_count_before']}")
        print(f"  缺失颜色: {result['area_stats']['missing_colors']}")
        print(f"  检测到颜色: {[b['color'] for b in regions]}")
        print("  RGB 范围:")
        for color, rng in result["color_ranges"].items():
            print(f"    {color:8s}: min={rng['rgb_min']}, "
                  f"max={rng['rgb_max']}, mean={rng['rgb_mean']}, "
                  f"count={rng['count']}")

        summary[key] = {
            "image_size": result["image_size"],
            "area_stats": result["area_stats"],
            "color_ranges": result["color_ranges"],
            "blobs_count": len(result["blobs"]),
            "kept_region_count": sum(1 for b in result["blobs"] if b["kept"]),
            "region_colors": [b["color"] for b in regions],
        }

    summary_path = os.path.join(output_dir, "summary.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"\n[INFO] 汇总已保存: {summary_path}")


if __name__ == "__main__":
    main()
