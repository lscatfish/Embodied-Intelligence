# SPDX-License-Identifier: Apache-2.0
"""任务二黑盒验证驱动（用户裁决 2026-09-30）：spawn 生产双进程跑 task2。

形态：

- ``embodied-sim`` 生产仿真器 CLI（三件套：机械臂 TCP / 视觉 TCP / Web 面板）
- ``embodied-agent serve`` 生产组合根（真 GUI / orchestrator / 全业务链）
- 任务驱动走生产入口 ``POST /api/text_command`` → 意图判断 → task2 → 任务卡
  拍照 → 卡解析 → 执行；AI 由驱动内的本地替身服务应答（``AI_BASE_URL`` 指
  127.0.0.1，意图/卡解析按场景表返回既定结果——AI 的「智能」被钉死，拍照/
  解析/执行链全走生产真代码）。src/ 零改动（2026-09-30 用户裁决，生产树
  锚定 7f00d38）
- 生产只读根目录 ``runtime_config``：run 前整包快照 + 切仿真口径
  （``data/sim_runtime_0927`` 同 ``tools/switch_runtime.py sim`` 口径），
  run 后整包恢复——实机现场资产不被验证污染
- 断言读生产 evidence 报告（``data/evidence/report_task2_*.json``）
- 场景配置按场景分体系：``fixtures/rigs/<场景>/``（sim_profiles + 可选
  env.overlay.json 覆盖层），想单独调某场景口径改它自己的目录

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

# 三件套 + Agent GUI + AI 替身端口（避开常跑服务的默认端口 8888/8000/8090/8080）
SIM_HOST = "127.0.0.1"
SIM_ROBOT_PORT = 18888
SIM_VISION_PORT = 18000
SIM_PANEL_PORT = 18090
AGENT_WEB_PORT = 18080
AI_STUB_PORT = 18100

# 仿真口径 runtime 根来源（tools/switch_runtime.py 同款：实机数据 z 平移生成，
# 模型 XY 在黑盒世界实测偏差 (−1.3,+2.4)mm——locate 模型路径重锚落点即准）
SIM_RUNTIME_SRC = REPO_ROOT / "data" / "sim_runtime_0927"
ROOT_RUNTIME = REPO_ROOT / "runtime_config"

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
    # AI 指向本地替身（驱动内起，按场景表应答意图/卡解析）——OpenAI 协议
    "AI_BASE_URL": f"http://{SIM_HOST}:{AI_STUB_PORT}/v1",
    "AI_API_KEY": "not-needed",
    "AI_MODEL": "scene-stub",
    "AI_TIMEOUT_S": "5.0",
}

TASK_TIMEOUT_S = 300.0

# 场景表（dump_scene_layouts.py 固化）：每场景注入前世界终态（块/托盘局部系）、
# 任务卡、步间裁判动作——黑盒按表布场/注入/挂钩子，摆场逻辑零复制
SCENES: dict[str, dict] = {
    (k.removeprefix("cal_") if k.startswith("cal_cal_") else k): v
    for k, v in json.loads((Path(__file__).resolve().parent / "scene_layouts.json").read_text(encoding="utf-8")).items()
}

# ─── 逐场景规则（rig 断言同源）：判卷诚实集合 / 档案毒化 / 标定分支 ───
# 合法结局 = 全部完成，或未完成步 reason 全落该场景诚实集合（不崩、不误放）。
_HONEST_BASE = frozenset({"tray_not_found", "tray_pose_uncertain", "placement_failed", "sequence_error_before_pick"})
_SCENE_RULES: dict[str, dict] = {
    # drift 族（rig _tray_drift_step2/_tray_drift_find_red）：板/块步间漂移后合法跳过
    "tray_drift_80mm": {"honest": _HONEST_BASE},
    "drift_red_30mm": {"honest": _HONEST_BASE},
    "drift_red_300mm": {"honest": _HONEST_BASE},
    "r2_source_partial": {"honest": _HONEST_BASE},
    # 毒化族（rig arch_*）：档案贴边失配——run 前文件级毒化（root 已快照，run 后
    # 整包恢复兜底），另许找块空检后的诚实 block_not_found
    "arch_block_broken": {"honest": _HONEST_BASE | {"block_not_found"}, "poison": ("source_area_obs", "BLUE")},
    "arch_tray_broken": {"honest": _HONEST_BASE | {"block_not_found"}, "poison": ("target_area_obs", "GREEN")},
    # CAL-跳自检（rig cal_skip e≈0 分支：对准时跳自检无代价；e≠0 分支依赖首标
    # 无模型路径，黑盒暂不覆盖——留 rig，缺口见 devlog）
    "cal_skip_selfcheck": {"skip_selfcheck": True},
}


def _verdict(scene: str, report: dict) -> int:
    """按场景规则判卷：全部完成 → 0；否则未完成步 reason 须全落诚实集合。"""
    if report.get("success"):
        return 0
    honest = _SCENE_RULES.get(scene, {}).get("honest")
    bad = [
        f"seq{s['seq']}({s.get('source_color')}→{s.get('target_color')}): {s.get('reason')}"
        for s in report.get("steps", [])
        if s["status"] != "completed" and s.get("reason") not in (honest or frozenset())
    ]
    if bad:
        print(f"[verdict] FAIL——非诚实原因: {'; '.join(bad)}", flush=True)
        return 1
    print(
        f"[verdict] PASS（诚实跳过口径——未完成步 reason 全部 ∈ {sorted(honest or ())}）",
        flush=True,
    )
    return 0


def _poison_profile_file(waypoint: str, color_en: str) -> None:
    """档案贴边故障注入（rig _poison_profile 同款，文件级）：把该色档案窗口整体
    替换为与当前渲染不可能相交的范围（H 20-25 橙窗毒蓝/绿）。agent 启动前落盘，
    启动时随档案仓加载——采样阶段跳过该色防覆写。"""
    path = ROOT_RUNTIME / "calibration" / "colors" / f"{waypoint}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["colors"][color_en] = {
        "samples": [
            {
                "ranges": [{"H": [20, 25], "S": [200, 255], "V": [200, 255]}],
                "area": 60000.0,
                "median_hsv": [22, 220, 220],
            }
        ]
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[poison] {waypoint}/{color_en} 档案已毒化（贴边失配故障注入）", flush=True)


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


def _switch_root_runtime(run_dir: Path) -> Path:
    """根 runtime_config 整包快照 + 切仿真口径（switch_runtime.py sim 同款文件面
    + observation_stations.json：实机决赛未用 target 子位，仿真 split 族考它）。

    生产只读根目录（相对 cwd），无口径切换接口——快照到 run_dir，切完 run 后
    整包恢复（run 内采样/富集/标定发布的写盘全部随之回收）。返回快照目录。
    """
    backup = run_dir / "root_runtime_backup"
    if backup.exists():
        shutil.rmtree(backup)
    shutil.copytree(ROOT_RUNTIME, backup)
    files = (
        "waypoints.json",
        "observation_stations.json",
        "calibration/camera_model.json",
        "calibration/colors/target_area_obs.json",
        "calibration/colors/target_sub_1.json",
        "calibration/colors/source_area_obs.json",
        "calibration/colors/source_sub_1.json",
    )
    for rel in files:
        src = SIM_RUNTIME_SRC / rel
        if src.is_file():
            shutil.copyfile(src, ROOT_RUNTIME / rel)
    w = json.loads((ROOT_RUNTIME / "waypoints.json").read_text(encoding="utf-8"))
    z = w["target_area_obs"]["z"]
    assert abs(z - 0.3211) < 0.001, f"切仿真口径自检失败: target_area_obs z={z:.4f}"
    # 站位表必须随切：实机档 target 子位为空（决赛未用 wide 站位），split 族
    # 考的恰是主位只见 4 槽、wide 子位补全——漏切 = tray_not_found 批量红灯
    stations = json.loads((ROOT_RUNTIME / "observation_stations.json").read_text(encoding="utf-8"))
    assert stations["areas"]["target"]["sub_stations"], "仿真口径站位表缺 target 子站位"
    print(f"[runtime] 根目录已切仿真口径（z={z:.4f}，快照 {backup.name}）", flush=True)
    return backup


def _restore_root_runtime(backup: Path) -> None:
    """根 runtime_config 整包恢复自快照（run 结束/异常都必经）。"""
    if not backup.is_dir():
        return
    if ROOT_RUNTIME.exists():
        shutil.rmtree(ROOT_RUNTIME)
    shutil.copytree(backup, ROOT_RUNTIME)
    shutil.rmtree(backup, ignore_errors=True)
    print("[runtime] 根目录已恢复实机口径", flush=True)


def _scene_env(scene: str, run_dir: Path) -> dict[str, str]:
    env = dict(BASE_ENV)
    env.update(
        {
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


_SLOTS = ("红", "橙", "黄", "绿", "蓝", "紫", "青")
_ZH_TO_EN = {"红": "RED", "橙": "ORANGE", "黄": "YELLOW", "绿": "GREEN", "蓝": "BLUE", "紫": "PURPLE", "青": "CYAN"}


def _sample_colors(skip: frozenset[tuple[str, str]] = frozenset()) -> None:
    """颜色档案 run 内重采（生产 GUI 采色链）：目标区六槽色 + 源区六块色各采
    一样本——sim_runtime 静态窗对当前渲染已陈旧（f1 实证：黄槽上真蓝块漂出
    V 窗漏检、蓝槽色块反成幽灵候选 → 复检误判 81mm → placement_failed）。
    写盘落 root（快照/恢复兜底，不污染实机）；毒化色跳过防覆写。
    """
    panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
    base = f"http://{SIM_HOST}:{AGENT_WEB_PORT}"
    waypoints = json.loads((FIXTURES_RIGS / "_template" / "runtime" / "waypoints.json").read_text(encoding="utf-8"))
    # target_sub_1 同采：split 族 wide 站位搜槽用它，sim_runtime 静态窗对当前
    # 渲染陈旧（split_hazard_purple 紫槽 tray_not_found 实证）
    for waypoint in ("target_area_obs", "source_area_obs", "target_sub_1"):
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
            if (waypoint, _ZH_TO_EN[zh]) in skip:
                continue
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
        print(f"[color] {waypoint} 采样 {hit} 色", flush=True)


_TRAY_COLOR_BLOCKS = ("red", "orange", "yellow", "green", "blue", "purple")


def _enrich_target_block_profiles(skip_en: str | None = None) -> None:
    """目标侧方块外观样本补齐（用户裁决 2026-09-30：构造档案覆盖方块）。

    目标区采色结构性只能采槽（无散块），复检/找块用槽档案找不到方块——方块
    v2 斑驳贴纸 vs 槽色块 v1 哑光材质分叉（#1970），真块落窗外漏检、空槽框成
    幽灵候选（f1 复检误判 81mm 实证）。档案多样本=多匹配器（或语义，
    color_profile.merge_samples）：把六色块临时搬到托盘旁目标视野内，经生产
    sample 链把方块样本并入 target_area_obs 档案——槽/块各开各窗互不干扰，
    复检出双候选后位置先验（#1884）择近真块。搬完重摆基准世界。
    """
    panel = f"http://{SIM_HOST}:{SIM_PANEL_PORT}"
    base = f"http://{SIM_HOST}:{AGENT_WEB_PORT}"
    view = _http_json(f"{panel}/api/panel/view", timeout=5.0)
    tray = view["tray"]
    # 六块 2×3 紧凑摆托盘 −y 侧（60mm 网格、居中，避开槽区且远离视野边缘——
    # 单行 60mm 跨距时 +x 端块（紫）贴视野缘漏检，split_cross 复检盲实证）
    spots = [(tray["x"] + dx, tray["y"] - 0.075 - 0.06 * row) for row in range(2) for dx in (-0.06, 0.0, 0.06)]
    for color, (x, y) in zip(_TRAY_COLOR_BLOCKS, spots, strict=True):
        if color == skip_en:
            continue
        _http_json(f"{panel}/api/blocks/{color}/move", payload={"x": x, "y": y, "yaw": 0.0}, timeout=10.0)
    waypoints = json.loads((FIXTURES_RIGS / "_template" / "runtime" / "waypoints.json").read_text(encoding="utf-8"))
    pose = waypoints["target_area_obs"]
    qw, qx, qy, qz = pose["qw"], pose["qx"], pose["qy"], pose["qz"]
    rx = math.degrees(math.atan2(2 * (qw * qx + qy * qz), 1 - 2 * (qx * qx + qy * qy)))
    ry = math.degrees(math.asin(max(-1.0, min(1.0, 2 * (qw * qy - qz * qx)))))
    rz = math.degrees(math.atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)))
    _http_json(
        f"{panel}/api/arm/goto",
        payload={"x": pose["x"], "y": pose["y"], "z": pose["z"], "rx": rx, "ry": ry, "rz": rz},
        timeout=60.0,
    )
    en_to_zh = {v: k for k, v in _ZH_TO_EN.items()}
    tray_en = {c.upper() for c in _TRAY_COLOR_BLOCKS}  # guessed_color 大写口径
    hit: list[str] = []

    def _sample_candidates() -> None:
        cap = _http_json(f"{base}/api/calibration/color/capture", payload={"waypoint": "target_area_obs"}, timeout=60.0)
        for c in cap["candidates"]:
            en = c.get("guessed_color")
            zh = en_to_zh.get(en)
            # 毒化色跳过（追加样本会稀释毒化前提）；槽色候选若与方块同报，重复
            # 采槽样本无害（同窗二次），关键是要把方块样本并进档案
            if zh is None or en == skip_en or en not in tray_en:
                continue
            _http_json(
                f"{base}/api/calibration/color/sample",
                payload={
                    "waypoint": "target_area_obs",
                    "color": zh,
                    "image_filename": cap["image_filename"],
                    "corners_px": c["corners_px"],
                },
                timeout=30.0,
            )
            hit.append(en)

    _sample_candidates()
    # 缺色补采：单独把缺色块挪到托盘正下方视野中心再拍一轮（防个别色贴缘漏检）
    missing = tray_en - set(hit) - {skip_en} if skip_en else tray_en - set(hit)
    if missing:
        miss_color = next(c for c in _TRAY_COLOR_BLOCKS if c.upper() in missing)
        _http_json(
            f"{panel}/api/blocks/{miss_color}/move",
            payload={"x": tray["x"], "y": tray["y"] - 0.055, "yaw": 0.0},
            timeout=10.0,
        )
        _sample_candidates()
    _apply_layout(SCENES["s0_baseline"], "基准世界复位（方块样本富集后）")
    missing_final = tray_en - set(hit) - {skip_en} if skip_en else tray_en - set(hit)
    note = f"（仍缺 {','.join(sorted(missing_final))}）" if missing_final else ""
    print(f"[color] target_area_obs 方块样本富集 {len(set(hit))} 色{note}", flush=True)


def _start_ai_stub(card: list[dict]):
    """本地 AI 替身（OpenAI chat 协议）：按场景表应答——意图恒 task2、卡方向
    恒正立、卡解析返回场景既定步骤 JSON（生产 parse_assembly_json 契约：
    {"tasks":[{"seq","block_color","target_kind","target_color"},...]}）。

    生产链全真（意图通道→任务卡拍照→解析→执行），只有大模型的「输出」被
    场景钉死——确定性、离线、零 token。返回 (server, thread)，run 结束停。
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    # 场景卡本就是扁平四字段契约（dump 自 rig run_card 的喂卡内容）——原样透传
    tasks = [
        {
            "seq": s["seq"],
            "block_color": s["block_color"],
            "target_kind": s["target_kind"],
            "target_color": s["target_color"],
        }
        for s in card
    ]
    card_json = json.dumps({"tasks": tasks}, ensure_ascii=False)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - 探活 GET /models（AIClient.probe 协议）
            payload = json.dumps({"object": "list", "data": [{"id": "scene-stub"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):  # noqa: N802 - http.server 约定
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            system = str((body.get("messages") or [{}])[0].get("content", ""))
            if "语音指令分类器" in system:
                content = "2"  # 0停/1任务一/2任务二/3其他/4复位（parse_intent 契约）
            elif "倒置" in system:
                content = "0"  # 正立（parse_orientation 契约）
            elif "装配指令解析器" in system:
                content = card_json
            else:  # 任务一场景描述等——黑盒不跑任务一，给一句占位
                content = "黑盒替身：场景描述占位"
            payload = json.dumps(
                {
                    "id": "scene-stub",
                    "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                },
                ensure_ascii=False,
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # 替身静默（命中细节由 agent 业务日志留痕）
            pass

    server = ThreadingHTTPServer((SIM_HOST, AI_STUB_PORT), Handler)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"[ai-stub] 本地替身就绪 :{AI_STUB_PORT}（卡 {len(tasks)} 步钉死）", flush=True)
    return server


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
    touch_z = green["z"] + 0.008 + 0.06 - 0.006  # 块心+半高 8mm（块高 16mm）+吸盘静止长 60mm-预压 2mm
    # TCP 运动路径贴锚（偏心 rig RIG_ANCHOR_BIAS 同款）：面板 arm/goto 路径
    # 不产生吸附接触（uvicorn 线程下引擎杯位不落，进程内等效路径正常——进程
    # 级差异），TCP 插值路径 1s 吸附成功实证；标定会话自身走 agent TCP 同路
    ax, ay = green["x"] - 0.004, green["y"] - 0.0014
    _tcp_arm_cmds(
        [
            (f"MOVEJ,{ax:.5f},{ay:.5f},{touch_z + 0.03:.5f},0,1,0,0,FAST", 3.0),
            (f"MOVEJ,{ax:.5f},{ay:.5f},{touch_z:.5f},0,1,0,0,FAST", 3.0),
        ]
    )
    print(f"[anchor] 吸盘已贴青块（板心锚位）顶面 ({green['x']:.3f},{green['y']:.3f},{touch_z:.3f})", flush=True)


def _calibrate(*, skip_selfcheck: bool = False) -> None:
    """标定自举（生产 GUI 链编排，rig run_calibration 同口径）：当场发布相机
    模型与平面基准——固化模型对黑盒世界渲染残差导致归中/复检两种位姿解算漂移
    67mm（十三跑实证），当场标定即自洽。步序：start（青锚 grid3x3 步长 25）→
    locate（#1942 锚定对心）→ sweep（27 点）→ selfcheck → review 发布 →
    plane 发布（块高 16mm / 槽高 2.6mm）。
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
    # selfcheck（e 反解修正——"常量偏一阶相消"的修正环节）；cal_skip 场景走
    # 显式跳过分支（rig cal_skip e≈0 口径：对准时跳自检无代价）
    if skip_selfcheck:
        _http_json(f"{base}/api/calibration/homography/step/selfcheck/skip", payload={}, timeout=30.0)
        print("[calib] selfcheck 显式跳过（cal_skip 场景口径，e 未修）", flush=True)
    else:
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
    spec = SCENES[scene]

    sim = _spawn_sim(run_dir, seed)
    agent: subprocess.Popen | None = None
    backup: Path | None = None
    ai_stub = None
    try:
        # 面板无 /api/health（那是 Agent GUI 的端点）；以引擎真值视图接口为就绪探针
        _wait_health(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/panel/view", sim)
        print(f"[sim] 面板就绪 :{SIM_PANEL_PORT}", flush=True)

        # 布场分两段（rig 同构）：基准世界（s0 散摆态）供贴锚/标定——场景
        # 摆场（45° 板/诱饵位等）在标定之后（rig 场景函数在 build 后摆场；先摆
        # 场景再标定会让锚/档案全歪——s1a locate 找不到 cyan、s5 全灭实证）
        layouts_dst = REPO_ROOT / "data" / "sim_layouts"
        layouts_dst.mkdir(exist_ok=True)
        for src in (FIXTURES_RIGS.parent / "sim_layouts").iterdir():
            if src.is_dir():
                shutil.copytree(src, layouts_dst / src.name, dirs_exist_ok=True)
        _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/layouts/load", payload={"name": "bj2"})
        _apply_layout(SCENES["s0_baseline"], "基准世界（贴锚/标定态）")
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

        # 根 runtime_config 切仿真口径（agent 只读根目录，7f00d38 生产现状）；
        # 毒化场景随后文件级注入（agent 启动加载）；AI 替身先于 agent 起
        backup = _switch_root_runtime(run_dir)
        rules = _SCENE_RULES.get(scene, {})
        if "poison" in rules:
            _poison_profile_file(*rules["poison"])
        ai_stub = _start_ai_stub(spec["card"])

        agent = _spawn_agent(scene, run_dir)
        _wait_health(f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/health", agent)
        print(f"[agent] GUI 就绪 :{AGENT_WEB_PORT}", flush=True)

        # 服务就绪门：agent 启动初期机械臂/视觉连接可能处于离线冷却（首连失败
        # 后 1s 冷却重试），标定 start 的前置 GETPOSE 会撞上——等健康探测转绿
        _wait_services()
        _sample_colors(skip=frozenset({rules["poison"]}) if "poison" in rules else frozenset())
        # 目标侧方块样本富集（#1970 口径补丁，用户裁决构造档案）：毒化色跳过
        _enrich_target_block_profiles(skip_en=rules.get("poison", (None, None))[1])
        _touch_anchor()
        _calibrate(skip_selfcheck=bool(rules.get("skip_selfcheck")))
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
        resp = _http_json(
            f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/text_command",
            payload={"text": "任务二，开始装配"},
        )
        print(f"[inject] /api/text_command → {resp}", flush=True)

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
        return _verdict(scene, report)
    finally:
        if not keep:
            for proc in (agent, sim):
                if proc is not None and proc.poll() is None:
                    _kill_tree(proc)
        if ai_stub is not None:
            ai_stub.shutdown()
        if backup is not None:
            _restore_root_runtime(backup)
        print(f"[cleanup] 运行目录：{run_dir}（sim.log/agent.log/logs/images 留档）", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", default="s0_baseline", help="场景名（scene_layouts.json 注册表）")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--keep", action="store_true", help="结束不杀进程（调试观察用）")
    args = parser.parse_args()
    if args.scene not in SCENES:
        print(f"场景未注册：{args.scene}（可用：{', '.join(sorted(SCENES))}）", file=sys.stderr)
        return 2
    try:
        return run_scene(args.scene, seed=args.seed, keep=args.keep)
    except Exception as exc:  # noqa: BLE001
        print(f"[fail] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
