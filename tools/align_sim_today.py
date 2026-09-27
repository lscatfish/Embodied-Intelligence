# SPDX-License-Identifier: Apache-2.0
"""把运行中的仿真面板世界对齐到 2026-09-27 上午实机终局实测。

数据来源（data/logs/20260927_095152.log，10:07–10:09 六步全过局 + 10:14 补紫槽）：
- 六槽位：各步找槽/复检精拍坐标（紫槽取 10:14 局找槽）
- 块起始位：各步表面找块精拍坐标（蓝块该步被跳过未测、青/粉/棕未上场——近似摆位，
  面板可拖拽修正）
- 任务卡 1/2：当日实拍照片（data/evidence/taskcard*.jpeg）经面板接口上传

用法：先 `uv run embodied-sim --nine-blocks`，再 `uv run python tools/align_sim_today.py`。
只写仿真世界（面板 HTTP），不碰 runtime_config / 仓库任何文件。
"""

from __future__ import annotations

import json
import math
import sys
import urllib.request
from pathlib import Path

PANEL = "http://127.0.0.1:8090"

# ── 2026-09-27 上午实测（机器人系，毫米）──
SLOTS_MM = {  # 槽位（找槽/复检精拍）
    "red": (275.1, 224.7),
    "yellow": (358.0, 238.1),
    "blue": (441.7, 252.5),
    "orange": (261.0, 298.4),
    "green": (345.5, 312.5),
    "purple": (429.2, 326.2),
}
BLOCKS_MM = {  # 块起始散摆（表面找块精拍；蓝/青/粉/棕 = 近似）
    "red": (455.2, -29.0),
    "green": (422.0, -5.1),
    "orange": (490.2, -50.4),
    "yellow": (276.7, -72.7),
    "purple": (477.9, -88.7),
    "blue": (525.0, -20.0),
    "cyan": (300.0, -45.0),
    "pink": (330.0, -68.0),
    "brown": (365.0, -90.0),
}
CARDS = {  # 当日实拍任务卡（slot → 图片路径）
    1: Path("data/evidence/taskcard1_20260927_095925_901.jpeg"),
    2: Path("data/evidence/taskcard2_20260927_100715_471.jpeg"),
}
# 工作台新中心（今日机器人系，米）：把台面搬到今日观察位(+0.33 区)下方
WB_CENTER = (0.36, 0.10)


def _post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        PANEL + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


def _post_bytes(path: str, data: bytes) -> dict:
    req = urllib.request.Request(PANEL + path, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def _get(path: str) -> dict:
    with urllib.request.urlopen(PANEL + path, timeout=10) as resp:
        return json.loads(resp.read())


def main() -> None:
    if len(sys.argv) > 1:
        global PANEL
        PANEL = sys.argv[1]

    # 1) 工作台：解锁 → 搬到今日观察位下方 → 复锁
    _post("/api/workbench/lock", {"locked": False})
    _post("/api/workbench/move", {"x": WB_CENTER[0], "y": WB_CENTER[1], "yaw": 0.0})
    _post("/api/workbench/lock", {"locked": True})
    print(f"工作台 → {WB_CENTER}（今日机器人系原点语义 = 仿真基系）")

    # 2) 托盘：六槽均值 = 盘心；列方向 (+84,+14)mm → 偏航 +9.5°
    mx = sum(p[0] for p in SLOTS_MM.values()) / 6 / 1000
    my = sum(p[1] for p in SLOTS_MM.values()) / 6 / 1000
    yaw = math.atan2(14.0, 84.0)
    tray_local = (mx - WB_CENTER[0], my - WB_CENTER[1])
    _post("/api/tray/move", {"x": tray_local[0], "y": tray_local[1], "yaw": yaw})
    print(f"托盘 → 局部 ({tray_local[0]:+.3f},{tray_local[1]:+.3f}) 偏航 {math.degrees(yaw):+.1f}°")

    # 3) 九块散摆（今日实测 / 近似）
    for color, (x, y) in BLOCKS_MM.items():
        local = (x / 1000 - WB_CENTER[0], y / 1000 - WB_CENTER[1])
        _post(f"/api/blocks/{color}/move", {"x": local[0], "y": local[1], "yaw": 0.0})
    print("九块 → 今日散摆（蓝/青/粉/棕为近似位，可面板拖拽）")

    # 4) 任务卡：当日实拍照片上传（只换图，不动位置）
    # 原图 4096×3072 级手机照片会撑爆出图页的 WebGL 纹理（20260927 夜实测：
    # 布局存档 5MB 卡图致每次启动预热首帧 TargetClosed）——先降采样长边 1600
    for slot, path in CARDS.items():
        if not path.exists():
            print(f"[skip] 卡{slot} 照片不存在: {path}")
            continue
        import cv2

        img = cv2.imread(str(path))
        h, w = img.shape[:2]
        scale = 1600 / max(h, w)
        ok, buf = cv2.imencode(
            ".jpg",
            cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA),
            [cv2.IMWRITE_JPEG_QUALITY, 88],
        )
        _post_bytes(f"/api/cards/{slot}/image", buf.tobytes())
        print(f"卡{slot} ← {path.name}（{w}x{h} 降采样后上传）")

    # 5) 回读校验
    view = _get("/api/panel/view")
    print(
        f"\n回读：块数 {len(view['blocks'])}，托盘 ({view['tray']['x']:+.3f},{view['tray']['y']:+.3f},"
        f"{math.degrees(view['tray']['yaw']):+.1f}°)，工作台 {view['workbench']['x']:+.3f},{view['workbench']['y']:+.3f}"
    )


if __name__ == "__main__":
    main()
