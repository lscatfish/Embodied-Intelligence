#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 summary.json 中按曝光组筛选最好和最差结果。

读取 results/summary.json，按曝光前缀（如 100k、120k、140k）分组，对每张图
评分，将每组最好和最差的结果文件（JSON + 可视化图）复制到 results/selected/，
并写入 selection_report.json 说明筛选依据。

评分公式：
    score = (6 - len(missing_colors)) * 10 + (kept_count / total_count) * 100

分数越高 = 检测效果越好（缺失颜色越少，通过率越高）。
"""

import os
import re
import json
import shutil
from collections import defaultdict


def extract_group(filename: str) -> str:
    """从文件名提取曝光组前缀（如 '100k_70.jpg' -> '100k'）。
    无匹配时回退为 'other'。"""
    m = re.match(r"(\d+k)", filename, re.IGNORECASE)
    return m.group(1).lower() if m else "other"


def score_image(entry: dict) -> float:
    """对一张图的检测结果评分，越高越好。"""
    area_stats = entry.get("area_stats", {})
    missing = len(area_stats.get("missing_colors", []))
    kept = area_stats.get("region_count_after", 0)
    total = area_stats.get("region_count_before", 1)
    if total == 0:
        total = 1
    return (6 - missing) * 10 + (kept / total) * 100


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    results_dir = os.path.join(base_dir, "results")
    summary_path = os.path.join(results_dir, "summary.json")
    selected_dir = os.path.join(results_dir, "selected")

    if not os.path.exists(summary_path):
        print(f"[ERROR] 未找到 summary.json: {summary_path}")
        print("        请先运行 run_color_detection.py。")
        return

    with open(summary_path, "r", encoding="utf-8") as f:
        summary = json.load(f)

    if not summary:
        print("[ERROR] summary.json 为空。")
        return

    # 按曝光组分组
    groups = defaultdict(list)
    for filename, entry in summary.items():
        group = extract_group(filename)
        score = score_image(entry)
        groups[group].append({
            "filename": filename,
            "score": round(score, 2),
            "entry": entry,
        })

    # 每组按分数降序排序
    for g in groups:
        groups[g].sort(key=lambda x: x["score"], reverse=True)

    os.makedirs(selected_dir, exist_ok=True)

    report = {}
    for group, items in sorted(groups.items()):
        if not items:
            continue
        best = items[0]
        worst = items[-1]

        for pick, label in [(best, "best"), (worst, "worst")]:
            base_name = os.path.splitext(pick["filename"])[0]
            for suffix, ext in [("_colors", ".json"), ("_result", ".jpg")]:
                src = os.path.join(results_dir, f"{base_name}{suffix}{ext}")
                dst = os.path.join(selected_dir,
                                   f"{group}_{label}{suffix}{ext}")
                if os.path.exists(src):
                    shutil.copy2(src, dst)
                    print(f"[INFO] 已复制: {group}/{label} <- "
                          f"{pick['filename']} ({suffix})")
                else:
                    print(f"[WARN] 未找到: {src}")

        report[group] = {
            "best": {
                "filename": best["filename"],
                "score": best["score"],
                "missing_colors": best["entry"]["area_stats"]
                    .get("missing_colors", []),
                "kept/total": f"{best['entry']['area_stats'].get('region_count_after',0)}/"
                              f"{best['entry']['area_stats'].get('region_count_before',0)}",
            },
            "worst": {
                "filename": worst["filename"],
                "score": worst["score"],
                "missing_colors": worst["entry"]["area_stats"]
                    .get("missing_colors", []),
                "kept/total": f"{worst['entry']['area_stats'].get('region_count_after',0)}/"
                              f"{worst['entry']['area_stats'].get('region_count_before',0)}",
            },
            "group_size": len(items),
        }

        print(f"\n[{group}] 共 {len(items)} 张图")
        print(f"  最好: {best['filename']} (score={best['score']})")
        print(f"  最差: {worst['filename']} (score={worst['score']})")

    report_path = os.path.join(selected_dir, "selection_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n[INFO] 筛选报告已保存: {report_path}")


if __name__ == "__main__":
    main()
