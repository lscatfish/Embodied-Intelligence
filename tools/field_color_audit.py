# SPDX-License-Identifier: Apache-2.0
"""赛场急救 · 颜色档案审计三合一：

1. 冲突审计（默认）：两站位档案 × 档案、档案 × 内置默认表，HSV 三轴全交（含 H 回绕）
2. 落窗查询：--hsv 155,90,120 → 这个像素会命中哪些窗
3. 现场照片诊断：--image [路径] → 照片里各色最大色块的中位 HSV + 命中哪些窗
   （路径缺省取 data/real 最新一张，无则 data/sim-real）

用法：
    uv run python tools/field_color_audit.py
    uv run python tools/field_color_audit.py --hsv 155,90,120
    uv run python tools/field_color_audit.py --image
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS  # noqa: E402

COLOR_DIR = ROOT / "runtime_config" / "calibration" / "colors"
ZH = {
    "红": "RED",
    "橙": "ORANGE",
    "黄": "YELLOW",
    "绿": "GREEN",
    "蓝": "BLUE",
    "紫": "PURPLE",
    "青": "CYAN",
    "粉": "PINK",
    "棕": "BROWN",
}


def load_stations() -> dict[str, dict[str, list[tuple]]]:
    """{站位: {色: [(H,S,V) 框]}}。"""
    out = {}
    for station in ("target_area_obs", "source_area_obs"):
        path = COLOR_DIR / f"{station}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))["colors"]
        boxes: dict[str, list[tuple]] = {}
        for color, entry in data.items():
            bl = []
            for sample in entry.get("samples", []):
                for r in sample.get("ranges", []):
                    bl.append((tuple(r["H"]), tuple(r["S"]), tuple(r["V"])))
            boxes[color] = bl
        out[station] = boxes
    return out


def default_boxes() -> dict[str, list[tuple]]:
    return {c: [(tuple(r["H"]), tuple(r["S"]), tuple(r["V"])) for r in v] for c, v in DEFAULT_THRESHOLDS.items()}


def h_spans(h: tuple[int, int]) -> list[tuple[int, int]]:
    lo, hi = h[0] % 180, h[1] % 180
    return [(lo, hi)] if lo <= hi else [(lo, 180), (0, hi)]


def in_box(box: tuple, h: int, s: int, v: int) -> bool:
    hb, sb, vb = box
    if not any(al <= h <= ah for al, ah in h_spans(hb)):
        return False
    return sb[0] <= s <= sb[1] and vb[0] <= v <= vb[1]


def overlap(a: tuple, b: tuple) -> tuple[float, float] | None:
    """两框交集体积 / 较小框体积。"""
    hs = []
    for al, ah in h_spans(a[0]):
        for bl, bh in h_spans(b[0]):
            lo, hi = max(al, bl), min(ah, bh)
            if hi >= lo:
                hs.append((lo, hi))
    if not hs:
        return None
    h_deg = sum(hi - lo + 1 for lo, hi in hs)
    s_lo, s_hi = max(a[1][0], b[1][0]), min(a[1][1], b[1][1])
    v_lo, v_hi = max(a[2][0], b[2][0]), min(a[2][1], b[2][1])
    if s_lo > s_hi or v_lo > v_hi:
        return None
    vol_a = sum(ah - al + 1 for al, ah in h_spans(a[0])) * (a[1][1] - a[1][0] + 1) * (a[2][1] - a[2][0] + 1)
    return float(h_deg), h_deg * (s_hi - s_lo + 1) * (v_hi - v_lo + 1) / vol_a


def span_txt(boxes: list[tuple]) -> str:
    parts = " ∪ ".join(f"H{h[0]}~{h[1]} S{s[0]}~{s[1]} V{v[0]}~{v[1]}" for h, s, v in boxes)
    return parts or "无档案"


def audit(stations: dict, dflt: dict) -> None:
    print("═══ 颜色档案冲突审计 ═══")
    for station, boxes in stations.items():
        print(f"\n── {station} 档案 ──")
        for c in sorted(boxes):
            print(f"  {c}: {span_txt(boxes[c])}")
        print("  档案内交叉：")
        found = False
        colors = sorted(boxes)
        for i, ca in enumerate(colors):
            for cb in colors[i + 1 :]:
                for ba in boxes[ca]:
                    for bb in boxes[cb]:
                        r = overlap(ba, bb)
                        if r:
                            print(f"  ⚠ {ca} × {cb}: H 重叠 {r[0]:.0f}°（较小框 {r[1]:.0%} 体积）")
                            found = True
        if not found:
            print("  ✓ 零相交")
        print("  档案 × 默认表：")
        found2 = False
        for ca in colors:
            for cb, db in dflt.items():
                if cb == ca:
                    continue
                for ba in boxes[ca]:
                    for bb in db:
                        r = overlap(ba, bb)
                        if r and r[1] >= 0.05:
                            print(f"  ⚠ 档案{ca} × 默认{cb}: H 重叠 {r[0]:.0f}°（{r[1]:.0%}）")
                            found2 = True
        if not found2:
            print("  ✓ 无显著交叉（<5% 体积）")


def query_hsv(stations: dict, dflt: dict, hsv: tuple[int, int, int]) -> None:
    h, s, v = hsv
    print(f"═══ 落窗查询 HSV=({h},{s},{v}) ═══")
    hits = []
    for station, boxes in stations.items():
        for c, bl in boxes.items():
            if any(in_box(b, h, s, v) for b in bl):
                hits.append(f"{station}:{c}")
    for c, bl in dflt.items():
        if any(in_box(b, h, s, v) for b in bl):
            hits.append(f"默认:{c}")
    print("  命中 → " + ("、".join(hits) if hits else "（无——该像素任何窗都不吃）"))


def image_scan(stations: dict, dflt: dict, image_path: Path) -> None:
    import cv2  # noqa: PLC0415 - 视觉 extra 依赖，按需导入
    import numpy as np  # noqa: PLC0415

    img = cv2.imread(str(image_path))
    if img is None:
        sys.exit(f"读图失败: {image_path}")
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    print(f"═══ 照片色块诊断 ═══\n图片: {image_path}  ({img.shape[1]}×{img.shape[0]})")
    for zh, en in ZH.items():
        all_boxes = (
            stations.get("target_area_obs", {}).get(en, [])
            + stations.get("source_area_obs", {}).get(en, [])
            + dflt.get(en, [])
        )
        if not all_boxes:
            continue
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for hb, sb, vb in all_boxes:
            for al, ah in h_spans(hb):
                m = cv2.inRange(hsv, (al, sb[0], vb[0]), (ah, sb[1], vb[1]))
                mask = cv2.bitwise_or(mask, m)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            print(f"  {zh}({en}): 窗内无任何像素")
            continue
        cnt = max(contours, key=cv2.contourArea)
        area = cv2.contourArea(cnt)
        if area < img.shape[0] * img.shape[1] / 2000:
            print(f"  {zh}({en}): 最大连通块仅 {area:.0f}px（碎片，忽略）")
            continue
        m = np.zeros(hsv.shape[:2], dtype=np.uint8)
        cv2.drawContours(m, [cnt], -1, 255, -1)
        mh, ms, mv = (int(np.median(hsv[..., i][m > 0])) for i in (0, 1, 2))
        hits = []
        for station, boxes in stations.items():
            if any(in_box(b, mh, ms, mv) for b in boxes.get(en, [])):
                hits.append(station)
        dhit = any(in_box(b, mh, ms, mv) for b in dflt.get(en, []))
        verdict = "、".join(hits) + " 档案" if hits else "❌ 无档案命中"
        if dhit:
            verdict += " + 默认窗"
        print(f"  {zh}({en}): 中位 HSV=({mh},{ms},{mv}) 面积{area:.0f}px → {verdict}")


def main() -> None:
    args = sys.argv[1:]
    stations, dflt = load_stations(), default_boxes()
    if args and args[0] == "--hsv":
        vals = tuple(int(x) for x in args[1].split(","))
        query_hsv(stations, dflt, vals)  # type: ignore[arg-type]
        return
    if args and args[0] == "--image":
        if len(args) > 1:
            path = Path(args[1])
        else:
            cands = sorted(
                (*(ROOT / "data" / "real").glob("*.jpeg"), *(ROOT / "data" / "real").glob("*.jpg")),
                key=lambda p: p.stat().st_mtime,
            )
            if not cands:
                cands = sorted((ROOT / "data" / "sim-real").glob("*.jpeg"), key=lambda p: p.stat().st_mtime)
            if not cands:
                sys.exit("data/real 与 data/sim-real 均无图片")
            path = cands[-1]
        image_scan(stations, dflt, path)
        return
    audit(stations, dflt)


if __name__ == "__main__":
    main()
