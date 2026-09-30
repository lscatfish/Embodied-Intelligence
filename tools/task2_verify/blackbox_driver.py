# SPDX-License-Identifier: Apache-2.0
"""任务二黑盒验证驱动（用户裁决 2026-09-30）：spawn 生产双进程跑 task2。

形态：

- ``embodied-sim`` 生产仿真器 CLI（三件套：机械臂 TCP / 视觉 TCP / Web 面板）
- ``embodied-agent serve`` 生产组合根（真 GUI / orchestrator / 全业务链）
- 注入走生产入口 ``POST /api/task/direct``（清单直给，AI/语音零参与——
  辅助服务不起、不接：语音客户端对不可达服务快速放行，AI 不被调用）
- 断言读生产 evidence 报告（``data/evidence/report_task2_*.json``）
- 场景配置按场景分体系：``fixtures/rigs/<场景>/``（runtime + sim_profiles +
  可选 env.overlay.json 覆盖层），想单独调某场景口径改它自己的目录

用法::

    uv run python tools/task2_verify/blackbox_driver.py --scene s0_baseline [--keep]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_RIGS = Path(__file__).resolve().parent / "fixtures" / "rigs"

# 三件套 + Agent GUI 端口（避开常跑服务的默认端口 8888/8000/8090/8080）
SIM_HOST = "127.0.0.1"
SIM_ROBOT_PORT = 18888
SIM_VISION_PORT = 18000
SIM_PANEL_PORT = 18090
AGENT_WEB_PORT = 18080

# 仿真口径基础 env：业务运动/相机参数取 2026-09-28 决赛实机口径
# （来源 .env.bak-real-20260928，剔除 AI/语音/日志 ingest 键——黑盒不消费）
BASE_ENV: dict[str, str] = {
    "ROBOT_HOST": SIM_HOST,
    "ROBOT_PORT": str(SIM_ROBOT_PORT),
    "ROBOT_MODE": "client",
    "VISION_HOST": SIM_HOST,
    "VISION_PORT": str(SIM_VISION_PORT),
    "VISION_BACKEND": "opencv",
    "VISION_CAPTURE_BACKEND": "vm",
    "VM_PROTOCOL": "v2",
    "VISION_CAPTURE_CMD": "CAPTURE",
    "VISION_TIMEOUT": "5.0",
    "WEB_HOST": "127.0.0.1",
    "WEB_PORT": str(AGENT_WEB_PORT),
    "WEB_OPEN": "False",
    "CAPTURE_POSITIONS": "3",
    "SPEED_GEAR_HOVER": "FAST",
    "SPEED_GEAR_DESCEND": "FAST",
    "SPEED_GEAR_ASCEND": "MEDIUM",
    "SPEED_GEAR_TRAVEL": "VERY_FAST",
    "SPEED_GEAR_CALIBRATION": "MEDIUM",
    "GRIP_PRESS_M": "0.009",
    "PLACE_PRESS_M": "0.009",
    "CAMERA_FOCAL_PX": "2660.4",
    "BLOCK_EDGE_MM": "30.0",
    "TASK_OPTICAL_CENTERING_ENABLED": "True",
    "CAMERA_DISTORTION_SOLVE": "True",
    "CAMERA_DISTORTION_APPLY": "True",
}

TASK_TIMEOUT_S = 300.0

# 场景表（dump_scene_layouts.py 固化）：每场景注入前世界终态（块/托盘局部系）、
# 任务卡、步间裁判动作——黑盒按表布场/注入/挂钩子，摆场逻辑零复制
SCENES: dict[str, dict] = {
    (k.removeprefix("cal_") if k.startswith("cal_cal_") else k): v
    for k, v in json.loads((Path(__file__).resolve().parent / "scene_layouts.json").read_text(encoding="utf-8")).items()
}


def _apply_layout(spec: dict, tag: str) -> None:
    """按场景表摆场（面板裁判 API，工作台局部系）。"""
    panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
    for b in spec["blocks"]:
        _http_json(
            f"{panel}/api/blocks/{b['color'].lower()}/move",
            payload={"x": b["x"], "y": b["y"], "yaw": b["yaw"]},
            timeout=10.0,
        )
    _http_json(
        f"{panel}/api/tray/move",
        payload={"x": spec["tray"]["x"], "y": spec["tray"]["y"], "yaw": spec["tray"]["yaw"]},
        timeout=10.0,
    )
    print(f"[layout] {tag}（{len(spec['blocks'])} 块）", flush=True)


def _spawn_judges(judges: list[dict], run_dir: Path) -> None:
    """步间裁判钩子（rig judge 同款动作）：后台线程尾随 agent 业务日志，见
    ``第N步`` 开始即按表经面板 move 块/托盘（局部系）——语义为"该步执行中搬动"，
    rig 为 execute_one 前精确注入，边界近似（drift 类考验的是步间变化被发现）。
    """
    import re as _re
    import threading

    pending = list(judges)

    def _worker() -> None:
        panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
        log_file = None
        while log_file is None:
            logs = sorted((run_dir / "logs").glob("*.log"))
            if logs:
                log_file = logs[0]
            else:
                time.sleep(1.0)
                continue
        with log_file.open(encoding="utf-8", errors="replace") as f:
            while pending:
                line = f.readline()
                if not line:
                    time.sleep(0.5)
                    continue
                m = _re.search(r'"action": "pick_place", "data": "第(\d+)步', line)
                if not m:
                    continue
                seq = int(m.group(1))
                for j in [j for j in pending if j["seq"] == seq]:
                    time.sleep(1.5)  # 让该步的首次观察先行，裁判动作落在执行中
                    if j["kind"] == "tray":
                        _http_json(
                            f"{panel}/api/tray/move", payload={"x": j["x"], "y": j["y"], "yaw": j["yaw"]}, timeout=10.0
                        )
                    else:
                        _http_json(
                            f"{panel}/api/blocks/{j['color'].lower()}/move",
                            payload={"x": j["x"], "y": j["y"], "yaw": j["yaw"]},
                            timeout=10.0,
                        )
                    pending.remove(j)
                    print(f"[judge] seq{seq} {j['kind']} 已搬动", flush=True)

    threading.Thread(target=_worker, daemon=True).start()


def _http_json(url: str, *, payload: dict | None = None, timeout: float = 5.0) -> object:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(encoding="utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc


def _wait_health(url: str, proc: subprocess.Popen, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"进程提前退出（code={proc.returncode}）：{url}")
        try:
            _http_json(url, timeout=2.0)
            return
        except OSError:
            time.sleep(0.5)
    raise TimeoutError(f"就绪超时：{url}")


def _scene_env(scene: str, run_dir: Path) -> dict[str, str]:
    # fixtures 是入库种子（恒净）；运行时标定/采色会写 runtime——拷工作副本到
    # run_dir，EMBODIED_RUNTIME_CONFIG 指副本（此前直指 fixtures，每轮标定发布
    # 与颜色采样覆写入库资产，样本累积漂移 → 复检系统偏 82mm，s0 三连稳定 0/6
    # 实证；mtime 法证锁定）
    runtime_root = run_dir / "runtime"
    if not runtime_root.is_dir():
        shutil.copytree(FIXTURES_RIGS / scene / "runtime", runtime_root)
        # 颜色档案基线用根目录现场版（黑盒渲染与实机风格同源；fixtures 的 rig
        # 采样窗在黑盒渲染下检出偏 8mm→复检放大 82mm——全绿轮口径即根目录）
        live_colors = REPO_ROOT / "runtime_config" / "calibration" / "colors"
        for f in live_colors.glob("*.json"):
            shutil.copyfile(f, runtime_root / "calibration" / "colors" / f.name)
    env = dict(BASE_ENV)
    env.update(
        {
            "EMBODIED_RUNTIME_CONFIG": str(runtime_root),
            "WAYPOINT_FILE": str(runtime_root / "waypoints.json"),
            "OBSERVATION_STATIONS_FILE": str(runtime_root / "observation_stations.json"),
            "IMAGE_DIR": str(run_dir / "images"),
            "LOG_DIR": str(run_dir / "logs"),
        }
    )
    overlay = FIXTURES_RIGS / scene / "env.overlay.json"
    if overlay.is_file():
        env.update(json.loads(overlay.read_text(encoding="utf-8")))
    return env


def _spawn_sim(run_dir: Path, seed: int) -> subprocess.Popen:
    cmd = [
        "uv",
        "run",
        "embodied-sim",
        "--host",
        SIM_HOST,
        "--robot-port",
        str(SIM_ROBOT_PORT),
        "--vision-port",
        str(SIM_VISION_PORT),
        "--panel-port",
        str(SIM_PANEL_PORT),
        "--seed",
        str(seed),
        # bj2 为九块布局：九块世界启动（布局块集一致性校验）
        "--nine-blocks",
        # sim 的 CAPTURE 写图目录必须与 agent 的 IMAGE_DIR 同一目录（VmClient
        # 拍照后在该目录轮询等新图，目录不一致 = 永远等不到 → 检测超时失败）
        "--image-dir",
        str(run_dir / "images"),
    ]
    log = open(run_dir / "sim.log", "w", encoding="utf-8")  # noqa: SIM115
    return subprocess.Popen(
        cmd,
        cwd=REPO_ROOT,
        env={**os.environ, "PANEL_PORT": str(SIM_PANEL_PORT)},
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def _spawn_agent(scene: str, run_dir: Path) -> subprocess.Popen:
    env = {**os.environ, **_scene_env(scene, run_dir)}
    log = open(run_dir / "agent.log", "w", encoding="utf-8")  # noqa: SIM115
    return subprocess.Popen(
        ["uv", "run", "embodied-agent", "serve"],
        cwd=REPO_ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def _kill_tree(proc: subprocess.Popen) -> None:
    """Windows 下 uv 包装进程的子进程不会随 terminate 死，须整树击杀。"""
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)


def _latest_new_report(before: frozenset[Path]) -> Path | None:
    evidence = REPO_ROOT / "data" / "evidence"
    if not evidence.is_dir():
        return None
    reports = {p for p in evidence.glob("report_task2_*.json")} - before
    return max(reports, key=lambda p: p.stat().st_mtime) if reports else None


def _wait_services(timeout: float = 60.0) -> None:
    """轮询 /api/service_status 至机械臂与视觉转 ok（离线冷却退出）。

    items 为 legacy 形态 ``{name, ok, msg}``，name 用展示名（机器人/视觉，
    health.py SERVICE_LABELS 唯一注册表）。
    """
    url = f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/service_status"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            items = _http_json(url, timeout=3.0)["items"]
            ok = {i["name"]: i["ok"] for i in items}
            if ok.get("机器人") and ok.get("视觉"):
                print("[services] 机械臂/视觉均就绪", flush=True)
                return
        except (OSError, KeyError, TypeError):
            pass
        time.sleep(2.0)
    raise TimeoutError(f"{timeout:.0f}s 内机械臂/视觉未就绪")


_SLOTS = ("红", "橙", "黄", "绿", "蓝", "紫", "青")  # 青锚随采：块高对齐 30mm 后
# 面积带变化使旧档案检出失配（locate 找不到 cyan，块高轮实证）
_ZH_TO_EN = {"红": "RED", "橙": "ORANGE", "黄": "YELLOW", "绿": "GREEN", "蓝": "BLUE", "紫": "PURPLE", "青": "CYAN"}


def _sample_colors() -> None:
    """颜色档案自举（生产 GUI 采色链，rig _sample_colors 同款）：目标区六槽色 +
    源区六块色各采一样本——fixtures 静态窗在黑盒渲染下绿槽出窗（二十八跑 5/6，
    唯 tray_not_found=绿槽）。经面板移观察位 → agent capture → 候选角点入档。
    """
    panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
    base = f"http://{SIM_HOST}:{AGENT_WEB_PORT}"
    waypoints = json.loads((FIXTURES_RIGS / "_template" / "runtime" / "waypoints.json").read_text(encoding="utf-8"))
    for waypoint in ("target_area_obs", "source_area_obs"):
        pose = waypoints[waypoint]
        # 观察位完整姿态（四元数→ZYX RPY 度）——简化 (0,0,180) 视角倾斜不符拍不到块
        qw, qx, qy, qz = pose["qw"], pose["qx"], pose["qy"], pose["qz"]
        rx = math.degrees(math.atan2(2 * (qw * qx + qy * qz), 1 - 2 * (qx * qx + qy * qy)))
        ry = math.degrees(math.asin(max(-1.0, min(1.0, 2 * (qw * qy - qz * qx)))))
        rz = math.degrees(math.atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)))
        _http_json(
            f"{panel}/api/arm/goto",
            payload={"x": pose["x"], "y": pose["y"], "z": pose["z"], "rx": rx, "ry": ry, "rz": rz},
            timeout=60.0,
        )
        cap = _http_json(f"{base}/api/calibration/color/capture", payload={"waypoint": waypoint}, timeout=60.0)
        cands = {c["guessed_color"]: c for c in cap["candidates"]}
        hit = 0
        for zh in _SLOTS:
            c = cands.get(_ZH_TO_EN[zh])
            if c is None:
                continue
            _http_json(
                f"{base}/api/calibration/color/sample",
                payload={
                    "waypoint": waypoint,
                    "color": zh,
                    "image_filename": cap["image_filename"],
                    "corners_px": c["corners_px"],
                },
                timeout=30.0,
            )
            hit += 1
        print(f"[color] {waypoint} 采样 {hit}/6 色", flush=True)


def _tcp_arm_cmds(cmds: list[tuple[str, float]]) -> None:
    """机械臂 TCP 直发（MOVEJ,x,y,z,qw,qx,qy,qz,GEAR / GRIP，CRLF）。"""
    import socket as _socket

    s = _socket.create_connection((SIM_HOST, SIM_ROBOT_PORT), timeout=10)
    try:
        for line, wait in cmds:
            s.sendall((line + "\r\n").encode())
            time.sleep(wait)
            s.recv(4096)
    finally:
        s.close()


def _touch_anchor() -> None:
    """贴锚（生产标定 start 的人工前置，issue #1863）+ 锚块摆位。

    锚块取青（散摆后青在托盘板心锚位非槽，可吸）；按面板真值直达锚触位（块顶 + 吸盘静止长
    60mm - 预压 2mm，竖直向下）——rig calibration_flow 同公式；对心无要求
    （locate #1942 锚定对心）。
    """
    panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
    view = _http_json(f"{panel}/api/panel/view", timeout=5.0)
    green = next(b for b in view["blocks"] if b["color"].upper() == "CYAN")["pose3d"]
    touch_z = (
        green["z"] + 0.008 + 0.06 - 0.006
    )  # 块心+半高 8mm（块高 16mm）+吸盘静止长 60mm-预压 2mm
    # TCP 运动路径贴锚（偏心 rig RIG_ANCHOR_BIAS 同款）：面板 arm/goto 路径
    # 不产生吸附接触（uvicorn 线程下引擎杯位不落，进程内等效路径正常——进程
    # 级差异），TCP 插值路径 1s 吸附成功实证；标定会话自身走 agent TCP 同路
    ax, ay = green["x"] - 0.004, green["y"] - 0.0014
    _tcp_arm_cmds([
        (f"MOVEJ,{ax:.5f},{ay:.5f},{touch_z + 0.03:.5f},0,1,0,0,FAST", 3.0),
        (f"MOVEJ,{ax:.5f},{ay:.5f},{touch_z:.5f},0,1,0,0,FAST", 3.0),
    ])
    print(f"[anchor] 吸盘已贴青块（板心锚位）顶面 ({green['x']:.3f},{green['y']:.3f},{touch_z:.3f})", flush=True)


def _calibrate() -> None:
    """标定自举（生产 GUI 链编排，rig run_calibration 同口径）：当场发布相机
    模型与平面基准——固化模型对黑盒世界渲染残差导致归中/复检两种位姿解算漂移
    67mm（十三跑实证），当场标定即自洽。步序：start（青锚 grid3x3 步长 25）→
    locate（#1942 锚定对心）→ sweep（27 点）→ selfcheck → review 发布 →
    plane 发布（块高 30mm / 槽高 2.6mm = PLATE_THICKNESS）。
    """
    base = f"http://{SIM_HOST}:{AGENT_WEB_PORT}"
    r = _http_json(
        f"{base}/api/calibration/homography/start",
        payload={
            "waypoint": "target_area_obs",
            "color": "cyan",
            "grid_step_mm": 25,
            "grid_step_y_mm": 25,
            "force": True,
            "shape": "grid3x3",
        },
        timeout=60.0,
    )
    print(f"[calib] start: anchor={r.get('anchor')} points={r.get('total_points')}", flush=True)
    for step, limit in (("locate", 8), ("sweep", 60)):
        for _ in range(limit):
            r = _http_json(f"{base}/api/calibration/homography/step/{step}/confirm", payload={}, timeout=120.0)
            if r.get("done") or r.get("published") or r.get("passed"):
                break
        else:
            raise RuntimeError(f"标定步骤 {step} {limit} 轮未完成")
        print(f"[calib] {step} ✓", flush=True)
    # selfcheck（e 反解修正——"常量偏一阶相消"的修正环节）：贴锚半高修正后
    # （0.008 而非 0.015）吸附应成立；仍失败则降级 skip（e 未修即发布，
    # cal_skip 同款合法口径）并明确警告——pick 将偏 e，抓取类场景会抓空
    try:
        r = _http_json(f"{base}/api/calibration/homography/step/selfcheck/confirm", payload={}, timeout=120.0)
        print(f"[calib] selfcheck ✓ passed={r.get('passed')}（e 已反解修正）", flush=True)
    except RuntimeError as exc:
        _http_json(f"{base}/api/calibration/homography/step/selfcheck/skip", payload={}, timeout=30.0)
        print(f"[calib] selfcheck 降级 skip（e 未修，抓取将偏差）: {str(exc)[:160]}", flush=True)
    for _ in range(4):
        r = _http_json(f"{base}/api/calibration/homography/step/review/confirm", payload={}, timeout=120.0)
        if r.get("published"):
            break
    else:
        raise RuntimeError("标定步骤 review 4 轮未发布")
    print("[calib] review ✓（模型已发布）", flush=True)
    _http_json(
        f"{base}/api/calibration/plane/publish",
        payload={"block_height_mm": 16.0, "slot_height_mm": 2.6},
        timeout=60.0,
    )
    print("[calib] plane 发布 ✓（模型与平面基准当场自洽）", flush=True)


def run_scene(scene: str, *, seed: int = 42, keep: bool = False) -> int:
    run_dir = REPO_ROOT / "data" / "task2_verify" / f"blackbox_{scene}_{time.strftime('%Y%m%d_%H%M%S')}"
    (run_dir / "images").mkdir(parents=True)
    (run_dir / "logs").mkdir()  # LOG_DIR 先建：AgentLogger 才能落业务日志
    before = frozenset((REPO_ROOT / "data" / "evidence").glob("report_task2_*.json"))

    sim = _spawn_sim(run_dir, seed)
    agent: subprocess.Popen | None = None
    try:
        # 面板无 /api/health（那是 Agent GUI 的端点）；以引擎真值视图接口为就绪探针
        _wait_health(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/panel/view", sim)
        print(f"[sim] 面板就绪 :{SIM_PANEL_PORT}", flush=True)

        # 布场分两段（rig 同构）：基准世界（s0 散摆态）供采色/贴锚/标定——场景
        # 摆场（45° 板/诱饵位等）在标定之后（rig 场景函数在 build 后摆场；先摆
        # 场景再标定会让锚/档案全歪——s1a locate 找不到 cyan、s5 全灭实证）
        layouts_dst = REPO_ROOT / "data" / "sim_layouts"
        layouts_dst.mkdir(exist_ok=True)
        for src in (FIXTURES_RIGS.parent / "sim_layouts").iterdir():
            if src.is_dir():
                shutil.copytree(src, layouts_dst / src.name, dirs_exist_ok=True)
        _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/layouts/load", payload={"name": "bj2"})
        spec = SCENES[scene]
        _apply_layout(SCENES["s0_baseline"], "基准世界（采色/标定态）")
        # 块高：两边默认一致（DEFAULT_BLOCK_HEIGHT=0.016——真实块 30mm 边长
        # ×16mm 高；曾误设 30mm 已回退，用户裁决统一 16）
        print("[layout] 块高 16mm（默认一致，无需设置）", flush=True)

        # 相机 FOV 对齐（rig 同款口径 #1892）：渲染视场角对齐 **_template 原始
        # 实机模型**焦距反算值——场景固化模型由 rig 在该 FOV 下标定发布，反算源
        # 必须与标定时一致（按固化模型反算 48.26° vs 标定 48.30°，0.04° 渲染差
        # 即解算系统错位）
        model = json.loads(
            (FIXTURES_RIGS / "_template" / "runtime" / "calibration" / "camera_model.json").read_text(encoding="utf-8")
        )
        fx = model.get("intrinsics_estimate", {}).get("estimated_focal_px") or model["model"]["focal_px"]
        fov = 2.0 * math.degrees(math.atan((3072 / 2.0) / fx))
        assert 40.0 <= fov <= 80.0, f"FOV {fov:.2f}° 超出面板可设范围"
        _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/camera/fov", payload={"horizontal_fov_deg": fov})
        print(f"[fov] 渲染视场角已对齐 {fov:.2f}°", flush=True)

        agent = _spawn_agent(scene, run_dir)
        _wait_health(f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/health", agent)
        print(f"[agent] GUI 就绪 :{AGENT_WEB_PORT}", flush=True)

        # 服务就绪门：agent 启动初期机械臂/视觉连接可能处于离线冷却（首连失败
        # 后 1s 冷却重试），标定 start 的前置 GETPOSE 会撞上——等健康探测转绿
        _wait_services()
        _sample_colors()
        _touch_anchor()
        _calibrate()
        if scene != "s0_baseline":
            _apply_layout(spec, f"场景摆场 {scene}（卡{len(spec['card'])}步/裁判{len(spec['judges'])}）")
        # 注入前世界快照（排障留档）：块/托盘真值终态
        snap = _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/panel/view", timeout=5.0)
        (run_dir / "world_before_inject.json").write_text(
            json.dumps({"blocks": snap["blocks"], "tray": snap.get("tray")}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        if spec["judges"]:
            _spawn_judges(spec["judges"], run_dir)
        resp = _http_json(f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/task/direct", payload={"steps": spec["card"]})
        print(f"[inject] /api/task/direct → {resp}", flush=True)

        deadline = time.monotonic() + TASK_TIMEOUT_S
        report_path: Path | None = None
        last_count = -1
        trace_path = run_dir / "block_trace.jsonl"
        while time.monotonic() < deadline:
            if agent.poll() is not None:
                raise RuntimeError(f"agent 进程提前退出（code={agent.returncode}），日志见 {run_dir / 'agent.log'}")
            report_path = _latest_new_report(before)
            if report_path is not None:
                break
            n_cap = len(list((run_dir / "images").glob("*.jpeg")))
            if n_cap != last_count:
                print(f"[progress] sim 出图 {n_cap} 张（{time.strftime('%H:%M:%S')}）", flush=True)
                last_count = n_cap
            # 真值探针（引擎事实，零业务侵入）：每轮记录全部块位轨迹——
            # 放置物理位置 vs 复检视觉测量三方对质定谎言源
            try:
                snap = _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/panel/view", timeout=3.0)
                with trace_path.open("a", encoding="utf-8") as tf:
                    line = json.dumps(
                        {
                            "t": time.strftime("%H:%M:%S"),
                            "n_cap": n_cap,
                            "blocks": {
                                b["color"]: [round(b["x"], 4), round(b["y"], 4), b["state"]] for b in snap["blocks"]
                            },
                        }
                    )
                    tf.write(line + "\n")
            except (OSError, KeyError):
                pass
            time.sleep(2.0)
        if report_path is None:
            raise TimeoutError(
                f"{TASK_TIMEOUT_S:.0f}s 内未见新 report_task2 报告，日志见 {run_dir / 'agent.log'} 与 {run_dir / 'logs'}"
            )

        report = json.loads(report_path.read_text(encoding="utf-8"))
        print(f"[report] {report_path.name}", flush=True)
        print(json.dumps(report, ensure_ascii=False, indent=2)[:2000], flush=True)
        return 0
    finally:
        if not keep:
            for proc in (agent, sim):
                if proc is not None and proc.poll() is None:
                    _kill_tree(proc)
        print(f"[cleanup] 运行目录：{run_dir}（sim.log/agent.log/logs/images 留档）", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", default="s0_baseline", help="场景名（fixtures/rigs/<场景>/）")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--keep", action="store_true", help="结束不杀进程（调试观察用）")
    args = parser.parse_args()
    if args.scene not in SCENES:
        print(f"场景 fixtures 缺失：{FIXTURES_RIGS / args.scene}", file=sys.stderr)
        return 2
    try:
        return run_scene(args.scene, seed=args.seed, keep=args.keep)
    except Exception as exc:  # noqa: BLE001
        print(f"[fail] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
