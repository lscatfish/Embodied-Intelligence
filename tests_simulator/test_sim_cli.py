"""仿真三件套一键启动测试（issue #408）。

runner 集成测试：三件套起在临时端口（port=0），用**真实 RobotClient + VmClient**
（src 侧客户端不改一行）探活通过，CAPTURE 出真渲染图落盘，面板 /api/snapshot 200；
Ctrl+C 路径用任务取消模拟，验证资源清理后三个端口全部释放（可重新绑定）。
单测试 <5s（time_scale 加速 + uvicorn 优雅关闭）。

CLI 解析测试：CliRunner 验证独立入口 `embodied-sim`（simulator.cli）的参数解析/帮助
文本/默认值取自 SimSettings（.env 实时加载、CLI 显式参数优先）；旧入口
`embodied-agent sim` 为薄转发并打印弃用提示。不真启动长跑服务——把 runner 入口
mock 成立即返回的协程（只伪造进程边界，不改业务逻辑）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

import simulator.cli as cli_module
from embodied_agent.cli import cli as agent_cli
from embodied_agent.robot.client import RobotClient
from embodied_agent.vision.vm_client import VmClient
from simulator.cli import main as sim_cli_main
from simulator.layout import FLANGE_HOME_Z
from simulator.runner import SimEndpoints, run_sim
from simulator.web import PANEL_DEFAULT_PORT

# ---------- runner 集成 ----------


@pytest.mark.asyncio
async def test_run_sim_full_stack_and_graceful_shutdown(tmp_path):
    """三件套同一世界起在临时端口：双 TCP 客户端探活 + CAPTURE 落盘 + 面板 200；
    取消任务（模拟 Ctrl+C）后全部资源清理、端口释放（可重新绑定）。"""
    image_dir = tmp_path / "images"
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        run_sim(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=42,
            image_dir=image_dir,
            time_scale=100.0,
            on_started=started.append,
        )
    )
    for _ in range(250):  # 最多等 5s 面板进入服务态
        if started:
            break
        await asyncio.sleep(0.02)
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    assert endpoints.panel_url.startswith("http://127.0.0.1:")

    # 机械臂：真实 RobotClient 探活 + GETPOSE（默认布局悬停位）
    robot = RobotClient("127.0.0.1", endpoints.robot_port)
    assert await robot.probe()
    pose = await robot.get_pose()
    assert pose.z == pytest.approx(FLANGE_HOME_Z)

    # 视觉：真实 VmClient 探活 + CAPTURE 出真渲染图落盘（真机 00_*.jpeg 命名）
    vm = VmClient("127.0.0.1", endpoints.vision_port, timeout=5.0, image_dir=str(image_dir))
    assert await vm.probe()
    captured = await vm.capture_task_card()
    assert Path(captured).name.startswith("00_") and Path(captured).exists()

    # 面板：/api/snapshot 200，快照即共享世界（trust_env=False 防环境代理拖慢回环请求）
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    assert len(response.json()["blocks"]) == 6

    # Ctrl+C 路径：任务取消 → finally 清理链（先停面板再关两个 TCP 服务端）
    await robot.close()
    await vm.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    # 资源清理验证：三个端口全部释放（可重新绑定；仍被占用时 start_server 抛 OSError）。
    # Windows 上对刚关闭端口发起 connect 有约 2s 的拒绝延迟，重绑定判定既快又更强。
    for port in (endpoints.robot_port, endpoints.vision_port, endpoints.panel_port):
        probe_server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", port)
        probe_server.close()
        await probe_server.wait_closed()


# ---------- CLI 解析（独立入口 embodied-sim） ----------


def _invoke_sim(monkeypatch, args: list[str]):
    """mock run_sim 为立即返回的协程后调独立入口，返回 (result, 收到的参数)。"""
    captured: dict = {}

    async def fake(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(cli_module, "run_sim", fake)
    result = CliRunner().invoke(sim_cli_main, args)
    return result, captured


def test_sim_help_lists_all_options():
    result = CliRunner().invoke(sim_cli_main, ["--help"])
    assert result.exit_code == 0
    for option in (
        "--host",
        "--robot-port",
        "--vision-port",
        "--panel-port",
        "--seed",
        "--image-dir",
        "--time-scale",
        "--capture-fail",
    ):
        assert option in result.output


def test_sim_forwards_options(monkeypatch, tmp_path):
    """显式参数原样转发给 run_sim，启动横幅打印三件套地址与对接指引。"""
    result, captured = _invoke_sim(
        monkeypatch,
        [
            "--host",
            "127.0.0.1",
            "--robot-port",
            "18888",
            "--vision-port",
            "18000",
            "--panel-port",
            "18090",
            "--seed",
            "7",
            "--image-dir",
            str(tmp_path / "imgs"),
            "--time-scale",
            "5",
            "--capture-fail",
        ],
    )
    assert result.exit_code == 0
    assert captured == {
        "host": "127.0.0.1",
        "robot_port": 18888,
        "vision_port": 18000,
        "panel_port": 18090,
        "seed": 7,
        "image_dir": str(tmp_path / "imgs"),
        "time_scale": 5.0,
        "capture_fail": True,
    }
    assert "127.0.0.1:18888" in result.output
    assert "ROBOT_HOST" in result.output and "VISION_HOST" in result.output


def test_sim_defaults_from_env(monkeypatch, tmp_path):
    """不传参时 robot/vision 端口与 image_dir 取 SimSettings（.env 实时加载），面板端口取 PANEL_DEFAULT_PORT。"""
    monkeypatch.setenv("ROBOT_PORT", "18888")
    monkeypatch.setenv("VISION_PORT", "18000")
    monkeypatch.setenv("IMAGE_DIR", str(tmp_path / "env_imgs"))
    result, captured = _invoke_sim(monkeypatch, [])
    assert result.exit_code == 0
    assert captured["robot_port"] == 18888
    assert captured["vision_port"] == 18000
    assert captured["image_dir"] == str(tmp_path / "env_imgs")
    assert captured["panel_port"] == PANEL_DEFAULT_PORT
    assert captured["seed"] is None
    assert captured["time_scale"] == 1.0
    assert captured["capture_fail"] is False


def test_sim_explicit_overrides_env(monkeypatch):
    """CLI 显式参数优先于 .env/环境变量。"""
    monkeypatch.setenv("ROBOT_PORT", "18888")
    result, captured = _invoke_sim(monkeypatch, ["--robot-port", "19999"])
    assert result.exit_code == 0
    assert captured["robot_port"] == 19999


def test_old_entry_forwards_with_deprecation(monkeypatch):
    """旧入口 embodied-agent sim 薄转发到独立入口并打印弃用提示。"""
    captured: dict = {}

    async def fake(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(cli_module, "run_sim", fake)
    result = CliRunner().invoke(agent_cli, ["sim", "--seed", "3"])
    assert result.exit_code == 0
    assert "embodied-sim" in result.output
    assert captured["seed"] == 3
