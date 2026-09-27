# SPDX-License-Identifier: Apache-2.0
"""把运行中的仿真面板世界对齐到 2026-09-27 上午实机终局实测（帧系 v2）。

对齐原则（用户裁决 2026-09-28）：以 runtime_config 点位为唯一权威——托盘摆到
目标区观察位看得到的位置、块摆到源区观察位看得到的位置，全部用上午日志的
机器人系坐标，不做"搬工作台套帧"式近似。

数据来源（全部帧系 v2 = 10:04 模型 + 10:06 点位）：
- 六槽位：data/logs/20260927_095152.log 10:07–10:09 六步局的找槽精拍坐标
  （红/紫取同局建档与手测互证值，与黄/蓝/橙/绿逐位一致）
- 块起始位：同局各步表面找块精拍（蓝块该步无记录、青/粉/棕未上场——近似摆位，
  面板可拖拽修正）
- 相机挂装：simulator.yaml camera 节 = 实机实测（09-25 效应标定组）；本脚本用
  上午归中移位反解的相机轴偏移 (100.7,44.1)mm 做几何对账
- 任务卡 1/2：当日实拍照片（data/evidence/taskcard*.jpeg）经面板接口上传

用法：先 `uv run embodied-sim --nine-blocks --seed 42`，再
`uv run python tools/align_sim_today.py`。对齐后自动 /api/layouts/save 存档
（重启自动恢复，不再每次手动跑）。只写仿真世界（面板 HTTP + 视觉 TCP），不碰
runtime_config / 仓库任何文件。
"""

from __future__ import annotations

import json
import math
import sys
import urllib.request
from pathlib import Path

from robot_protocol.pose import RobotPose

PANEL = "http://127.0.0.1:8090"
LAYOUT_NAME = "today-0927-v2"
# 仿真专用 runtime（z 平移 −66.486mm，make_sim_runtime.py 生成）：仿真台面 z=0，
# 实机桌面在机器人系 +66.5mm——点位/平面/模型整体平移后相对几何与实机逐位一致
SIM_RUNTIME = Path("data/sim_runtime_0927")

# ── 2026-09-27 上午实测（机器人系 v2，毫米）──
SLOTS_MM = {  # 槽位（10:07 局找槽/建档精拍；排布实测 [红黄蓝 / 橙绿紫]，列距 85 行距 75）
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
# 工作台位（机器人系 v2，米）：取全部活动点（点位+对象+观察轴落点）包围盒中心，
# ±0.6 台面全兼容（见脚本尾部台面覆盖核查）
WB = (0.42, 0.10, 0.0)
# 任务卡世界位（米）：摆在任务卡观察位 (0.574,0.037) 轴落点 (0.674,0.081) 附近，
# 避开托盘（x≤0.457）与块簇（y≤-0.005）
CARDS_WORLD = {1: (0.64, -0.10), 2: (0.64, 0.26)}
# 相机轴偏移锚（米，机器人系）：上午归中移位反解——对象坐标 − (点位 + 移位) 在
# 槽面/块顶两平面恒为 (100.7,44.1)/(101.1,43.4)，用于验证挂装一致性
CAM_AXIS_OFFSET_SLOT = (0.1007, 0.0441)


def _post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        PANEL + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def _post_bytes(path: str, data: bytes) -> dict:
    req = urllib.request.Request(PANEL + path, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def _get(path: str) -> dict:
    with urllib.request.urlopen(PANEL + path, timeout=10) as resp:
        return json.loads(resp.read())


def _fit_tray() -> tuple[float, float, float]:
    """六槽实测 → 盘心 + 偏航（列向均值向量定角，均值定心）。"""
    mx = sum(p[0] for p in SLOTS_MM.values()) / 6
    my = sum(p[1] for p in SLOTS_MM.values()) / 6
    cols = [
        (SLOTS_MM["yellow"][0] - SLOTS_MM["red"][0], SLOTS_MM["yellow"][1] - SLOTS_MM["red"][1]),
        (SLOTS_MM["blue"][0] - SLOTS_MM["yellow"][0], SLOTS_MM["blue"][1] - SLOTS_MM["yellow"][1]),
        (SLOTS_MM["green"][0] - SLOTS_MM["orange"][0], SLOTS_MM["green"][1] - SLOTS_MM["orange"][1]),
        (SLOTS_MM["purple"][0] - SLOTS_MM["green"][0], SLOTS_MM["purple"][1] - SLOTS_MM["green"][1]),
    ]
    vx = sum(c[0] for c in cols) / len(cols)
    vy = sum(c[1] for c in cols) / len(cols)
    return mx / 1000.0, my / 1000.0, math.atan2(vy, vx)


def _rpy_deg(q: dict) -> tuple[float, float, float]:
    """四元数 → Z-Y-X 序 RPY（度），供 /api/arm/goto。"""
    import numpy as np

    qw, qx, qy, qz = q["qw"], q["qx"], q["qy"], q["qz"]
    rot = np.array(
        [
            [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
            [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
            [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)],
        ]
    )
    rz = math.degrees(math.atan2(rot[1, 0], rot[0, 0]))
    ry = math.degrees(math.atan2(-rot[2, 0], math.hypot(rot[2, 1], rot[2, 2])))
    rx = math.degrees(math.atan2(rot[2, 1], rot[2, 2]))
    return rx, ry, rz


def align() -> None:
    # 0) 渲染 FOV 对齐实机（激活档案可能还是默认 60°——真机 47.896°，f 差 29%，
    #    检测场会被压扁；档案不入库，每次对齐都显式压一遍并落盘）
    _post("/api/camera/fov", {"horizontal_fov_deg": 47.896})
    _post("/api/camera/fov/save", {})
    print("渲染 FOV → 47.896°（实机口径，已落激活档案）")

    # 1) 工作台：解锁 → 实测活动域中心 → 复锁
    _post("/api/workbench/lock", {"locked": False})
    _post("/api/workbench/move", {"x": WB[0], "y": WB[1], "yaw": WB[2]})
    _post("/api/workbench/lock", {"locked": True})
    print(f"工作台 → ({WB[0]:+.3f},{WB[1]:+.3f}) 偏航 {math.degrees(WB[2]):+.1f}°")

    # 2) 托盘：六槽拟合盘心 + 偏航（仿真槽格已按实测 [红黄蓝/橙绿紫] 85×75 对齐）
    tx, ty, yaw = _fit_tray()
    local = (tx - WB[0], ty - WB[1])
    _post("/api/tray/move", {"x": local[0], "y": local[1], "yaw": yaw})
    print(f"托盘 → 世界 ({tx:+.3f},{ty:+.3f}) 偏航 {math.degrees(yaw):+.2f}°（局部 ({local[0]:+.3f},{local[1]:+.3f})）")

    # 3) 九块散摆（上午实测 / 近似）
    for color, (x, y) in BLOCKS_MM.items():
        loc = (x / 1000 - WB[0], y / 1000 - WB[1])
        _post(f"/api/blocks/{color}/move", {"x": loc[0], "y": loc[1], "yaw": 0.0})
    print("九块 → 上午散摆（蓝/青/粉/棕为近似位，可面板拖拽）")

    # 4) 任务卡：摆到卡观察位视野内 + 当日实拍照片上传
    #    原图 4096×3072 级手机照片会撑爆出图页 WebGL 纹理（20260927 夜实测），
    #    先降采样长边 1600 再传
    for slot, world in CARDS_WORLD.items():
        _post(f"/api/cards/{slot}/move", {"x": world[0] - WB[0], "y": world[1] - WB[1]})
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

    # 5) 回读 + 存档（重启自动恢复——旧版漏存档，重启即丢对齐）
    view = _get("/api/panel/view")
    print(
        f"\n回读：块数 {len(view['blocks'])}，托盘 ({view['tray']['x']:+.3f},{view['tray']['y']:+.3f},"
        f"{math.degrees(view['tray']['yaw']):+.1f}°)，工作台 ({view['workbench']['x']:+.3f},{view['workbench']['y']:+.3f})"
    )
    _post("/api/layouts/save", {"name": LAYOUT_NAME})
    print(f"布局已存档: {LAYOUT_NAME}（下次启动自动恢复）")


def verify_camera_mount() -> None:
    """几何对账：仿真相机（yaml 实测挂装）在目标观察位姿态下的轴落点偏移
    应与上午归中反解值 (100.7,44.1)mm 一致——挂装一致则上午所有归中语义平移成立。"""
    from dataclasses import replace

    from simulator.config.mount import load_toolhead_mount
    from simulator.render.camera import VirtualCamera
    from simulator.world.entities import ToolHead

    waypoints = json.load(open(SIM_RUNTIME / "waypoints.json", encoding="utf-8"))
    tgt = waypoints["target_area_obs"]
    mount = load_toolhead_mount()
    toolhead = ToolHead(
        camera_dx=mount.camera_dx,
        camera_dy=mount.camera_dy,
        camera_dz=mount.camera_dz,
        camera_rx=mount.camera_rx,
        camera_ry=mount.camera_ry,
        camera_rz=mount.camera_rz,
    )
    pose = RobotPose(x=tgt["x"], y=tgt["y"], z=tgt["z"], qw=tgt["qw"], qx=tgt["qx"], qy=tgt["qy"], qz=tgt["qz"])
    view = VirtualCamera().view_from_toolhead(replace(toolhead, flange=pose))
    eye = view.center
    tt = (0.0031 - eye[2]) / view.rotation[2, 2]  # 轴 ∩ 槽面（板 2.6 + 印刷 0.5mm）
    hit = (eye[0] + tt * view.rotation[0, 2], eye[1] + tt * view.rotation[1, 2])
    offset = (hit[0] - tgt["x"], hit[1] - tgt["y"])
    delta = math.hypot(offset[0] - CAM_AXIS_OFFSET_SLOT[0], offset[1] - CAM_AXIS_OFFSET_SLOT[1])
    print(
        f"\n相机轴偏移：仿真 ({offset[0] * 1000:+.1f},{offset[1] * 1000:+.1f})mm vs 上午反解 "
        f"({CAM_AXIS_OFFSET_SLOT[0] * 1000:+.1f},{CAM_AXIS_OFFSET_SLOT[1] * 1000:+.1f})mm → 偏差 {delta * 1000:.1f}mm"
    )
    assert delta < 0.003, f"相机挂装对账失败：偏差 {delta * 1000:.1f}mm"
    print("相机挂装对账通过（<3mm）——yaml 挂装即实机口径")


def verify_waypoints_and_detect() -> None:
    """全点位台面覆盖 + 逐点位直达（= agent 观察位按钮同一通道）+ 目标位/源位
    检测坐标与上午日志对账（上午真实相机模型换算，逐位比对）。"""
    import asyncio

    import cv2

    from embodied_agent.camera.store import CameraModelStore
    from embodied_agent.vision.capture import VmFrameSource
    from embodied_agent.vision.opencv.detector import ColorDetector
    from embodied_agent.vision.vm.client import VmClient
    from robot_protocol.colors import to_en

    waypoints = json.load(open(SIM_RUNTIME / "waypoints.json", encoding="utf-8"))
    table_half = 0.6
    points = [(n, p) for n, p in waypoints.items() if not (p["x"] == 0 and p["y"] == 0 and p["z"] == 0)]
    for name, p in points:
        assert abs(p["x"] - WB[0]) <= table_half and abs(p["y"] - WB[1]) <= table_half, f"{name} 出台面范围"
    print(f"台面覆盖：{len(points)} 点位全部在 ±{table_half}m 台面内")

    for name, p in points:
        rx, ry, rz = _rpy_deg(p)
        _post("/api/arm/goto", {"x": p["x"], "y": p["y"], "z": p["z"], "rx": rx, "ry": ry, "rz": rz})
    print(f"全部 {len(points)} 点位直达完成（无飞出）")

    stored = CameraModelStore(str(SIM_RUNTIME / "calibration" / "camera_model.json")).load()
    assert stored is not None, "上午相机模型缺失"
    model = stored.model
    plane = stored.plane_archives
    fs = VmFrameSource(VmClient("127.0.0.1", 8000, timeout=5.0, image_dir="data/sim-real"))
    det = ColorDetector()

    def _pose(p: dict) -> RobotPose:
        return RobotPose(x=p["x"], y=p["y"], z=p["z"], qw=p["qw"], qx=p["qx"], qy=p["qy"], qz=p["qz"])

    async def _caps(stations: list[dict]) -> list[str]:
        # 逐站位：goto → 抓帧（goto 是同步 HTTP，脚本语境下短暂阻塞可接受）
        paths = []
        for st in stations:
            _post(
                "/api/arm/goto",
                {"x": st["x"], "y": st["y"], "z": st["z"], **dict(zip(("rx", "ry", "rz"), _rpy_deg(st)))},
            )
            paths.append(await fs.capture())
        return paths

    # 目标位：六槽对账（槽面平面）。主站位 + 子站位合并——仿真相机主点居中，
    # col0 槽（红/橙）贴画幅边可能裁切（真机主点非对称看得全）；业务链本就用
    # 首选位 + 子站位搜索兜底，对账取两站位命中并集
    slot_hits: dict[str, tuple[float, float]] = {}
    all_stations = [waypoints[name] for name in ("target_area_obs", "target_sub_1", "source_area_obs", "source_sub_1")]
    all_imgs = [cv2.imread(path) for path in asyncio.run(_caps(all_stations))]
    stations, imgs = all_stations[:2], all_imgs[:2]
    for st, img in zip(stations, imgs):
        for color, (ex, ey) in SLOTS_MM.items():
            if color in slot_hits:
                continue
            dets = det.detect(img, to_en(color).upper())
            if not dets:
                continue
            d = min(dets, key=lambda d: math.hypot(d["center_u"] - 1536, d["center_v"] - 1024))
            wx, wy = model.transform(
                d["center_u"], d["center_v"], capture_pose=_pose(st), plane_touch_z=plane.slot_floor_touch_z
            )
            slot_hits[color] = (wx, wy)
    print("\n六槽对账（目标区主+子站位 · 上午模型换算 vs 上午精拍）：")
    worst = 0.0
    for color, (ex, ey) in SLOTS_MM.items():
        if color not in slot_hits:
            print(f"  {color}: 未检出！")
            worst = 999.0
            continue
        wx, wy = slot_hits[color]
        err = math.hypot(wx - ex, wy - ey)
        worst = max(worst, err)
        print(f"  {color}: ({wx:.1f},{wy:.1f}) vs ({ex},{ey}) → {err:.1f}mm")
    assert worst < 10.0, f"槽位对账超差 {worst:.1f}mm"

    # 源位：五已知块对账（块顶平面；主+子站位合并——黄块贴主站位画幅边，与业务
    # 链的子站位搜索同口径）
    print("\n已知五块对账（源区主+子站位）：")
    block_hits: dict[str, tuple[float, float]] = {}
    for st, img in zip(all_stations[2:], all_imgs[2:]):
        for color in ("red", "green", "orange", "yellow", "purple"):
            if color in block_hits:
                continue
            dets = det.detect(img, to_en(color).upper())
            if not dets:
                continue
            d = min(dets, key=lambda d: math.hypot(d["center_u"] - 1536, d["center_v"] - 1024))
            wx, wy = model.transform(
                d["center_u"], d["center_v"], capture_pose=_pose(st), plane_touch_z=plane.table_touch_z
            )
            block_hits[color] = (wx, wy)
    worst_b = 0.0
    for color in ("red", "green", "orange", "yellow", "purple"):
        ex, ey = BLOCKS_MM[color]
        if color not in block_hits:
            print(f"  {color}: 未检出！")
            worst_b = 999.0
            continue
        wx, wy = block_hits[color]
        err = math.hypot(wx - ex, wy - ey)
        worst_b = max(worst_b, err)
        print(f"  {color}: ({wx:.1f},{wy:.1f}) vs ({ex},{ey}) → {err:.1f}mm")
    assert worst_b < 10.0, f"块位对账超差 {worst_b:.1f}mm"
    print(f"\n对账通过：槽最差 {worst:.1f}mm / 块最差 {worst_b:.1f}mm（<10mm 预算）")


def main() -> None:
    if len(sys.argv) > 1:
        global PANEL
        PANEL = sys.argv[1]
    align()
    verify_camera_mount()
    verify_waypoints_and_detect()
    print("\n对齐完成：布局已存档，观察位按钮（agent GUI）与点位全部在台面内。")


if __name__ == "__main__":
    main()
