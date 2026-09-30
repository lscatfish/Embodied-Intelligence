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

# s0 基线卡 = 六步入槽（与进程内 harness.SIX_PLUS_ZERO 同卡，纯 HTTP 层独立声明）
S0_STEPS = [
    {"seq": 1, "block_color": "红", "target_kind": "tray", "target_color": "黄"},
    {"seq": 2, "block_color": "绿", "target_kind": "tray", "target_color": "红"},
    {"seq": 3, "block_color": "橙", "target_kind": "tray", "target_color": "蓝"},
    {"seq": 4, "block_color": "蓝", "target_kind": "tray", "target_color": "紫"},
    {"seq": 5, "block_color": "黄", "target_kind": "tray", "target_color": "橙"},
    {"seq": 6, "block_color": "紫", "target_kind": "tray", "target_color": "绿"},
]

TASK_TIMEOUT_S = 300.0


def _http_json(url: str, *, payload: dict | None = None, timeout: float = 5.0) -> object:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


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
    runtime_root = FIXTURES_RIGS / scene / "runtime"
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
        # bj2 为九块布局：sim 须九块世界启动（布局加载有块集一致性校验，
        # 六块世界加载九块布局=块位失效 → tray_not_found，六跑实证）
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
    for step, limit in (("locate", 8), ("sweep", 60), ("selfcheck", 4), ("review", 4)):
        for _ in range(limit):
            r = _http_json(f"{base}/api/calibration/homography/step/{step}/confirm", payload={}, timeout=120.0)
            if r.get("done") or r.get("published") or r.get("passed"):
                break
        else:
            raise RuntimeError(f"标定步骤 {step} {limit} 轮未完成")
        print(f"[calib] {step} ✓", flush=True)
    _http_json(
        f"{base}/api/calibration/plane/publish",
        payload={"block_height_mm": 30.0, "slot_height_mm": 2.6},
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

        # 布场：把随库布局 fixture 同步进面板布局目录并加载（黑盒 sim 起的是
        # 默认世界，不加载布局则托盘/块位置与 runtime 点位不配套 → tray_not_found）
        layouts_dst = REPO_ROOT / "data" / "sim_layouts"
        layouts_dst.mkdir(exist_ok=True)
        for src in (FIXTURES_RIGS.parent / "sim_layouts").iterdir():
            if src.is_dir():
                shutil.copytree(src, layouts_dst / src.name, dirs_exist_ok=True)
        _http_json(f"http://{SIM_HOST}:{SIM_PANEL_PORT}/api/layouts/load", payload={"name": "bj2"})
        print("[layout] bj2 布局已加载", flush=True)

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
        _calibrate()
        resp = _http_json(f"http://{SIM_HOST}:{AGENT_WEB_PORT}/api/task/direct", payload={"steps": S0_STEPS})
        print(f"[inject] /api/task/direct → {resp}", flush=True)

        deadline = time.monotonic() + TASK_TIMEOUT_S
        report_path: Path | None = None
        last_count = -1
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
    if not (FIXTURES_RIGS / args.scene / "runtime").is_dir():
        print(f"场景 fixtures 缺失：{FIXTURES_RIGS / args.scene}", file=sys.stderr)
        return 2
    try:
        return run_scene(args.scene, seed=args.seed, keep=args.keep)
    except Exception as exc:  # noqa: BLE001
        print(f"[fail] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
