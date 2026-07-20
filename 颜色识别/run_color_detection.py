#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量测试脚本：对 6 张不同曝光图片运行颜色区域块检测，并汇总 RGB 范围。"""

import os
import json
import cv2
from color_range_detector import ColorRangeDetector


def sort_blobs(blobs):
    """按空间位置排序：先按 y 行排序，同行按 x 排序。"""
    subset = [b for b in blobs if b["kept"]]
    subset.sort(key=lambda b: (b["cy"] // 200, b["cx"]))
    return subset


def collect_images(test_dir: str) -> list:
    """收集 test 文件夹下的所有图片路径（支持 jpg/jpeg/png），按文件名排序。"""
    images = []
    for f in os.listdir(test_dir):
        ext = os.path.splitext(f)[1].lower()
        if ext in (".jpg", ".jpeg", ".png"):
            images.append(os.path.join(test_dir, f))
    images.sort()
    return images


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    test_dir = os.path.join(base_dir, "test")
    os.makedirs(test_dir, exist_ok=True)
    output_dir = os.path.join(base_dir, "results")
    os.makedirs(output_dir, exist_ok=True)

    image_paths = collect_images(test_dir)
    if not image_paths:
        print(f"[ERROR] 未在 {test_dir} 找到任何图片，请将照片放入该文件夹后重试。")
        return

    detector = ColorRangeDetector(
        area_tolerance=0.15,
        region_split_ratio=2/3,
        merge_distance=40,
        rgb_margin=10,
    )

    summary = {}
    for path in image_paths:
        print(f"\n[INFO] 正在处理: {os.path.basename(path)}")
        result = detector.detect(path, output_dir)
        if not result:
            continue

        key = os.path.basename(path)
        regions = sort_blobs(result["blobs"])
        print(f"  图片尺寸: {result['image_size']}")
        print(f"  区域块参考面积: {result['area_stats']['ref_area']}")
        print(f"  区域块通过/总数: {result['area_stats']['region_count_after']}/{result['area_stats']['region_count_before']}")
        print(f"  缺失颜色: {result['area_stats']['missing_colors']}")
        print(f"  检测到的区域块颜色: {[b['color'] for b in regions]}")
        print("  各颜色 RGB 范围:")
        for color, rng in result["color_ranges"].items():
            print(f"    {color:8s}: min={rng['rgb_min']}, max={rng['rgb_max']}, mean={rng['rgb_mean']}, count={rng['count']}")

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
    print(f"\n[INFO] 汇总结果已保存: {summary_path}")


if __name__ == "__main__":
    main()
