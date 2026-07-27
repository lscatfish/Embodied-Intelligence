"""预检真实探活测试：机器人 GETPOSE 往返 / 视觉非法命令探活 / 三项并发。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.gui.server import GuiServer


def _make_gui(tmp_path, robot_ok: bool, vision_ok: bool) -> GuiServer:
    config = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = GuiServer(config)
    ctx = MagicMock()
    ctx.config = config
    ctx.robot.probe = AsyncMock(return_value=robot_ok)
    ctx.vision.probe = AsyncMock(return_value=vision_ok)
    ctx.speech.is_connected = True
    orchestrator = MagicMock()
    orchestrator.ctx = ctx
    gui.set_orchestrator(orchestrator)
    return gui


class TestPrecheck:
    @pytest.mark.asyncio
    async def test_probes_are_real_roundtrips(self, tmp_path):
        gui = _make_gui(tmp_path, robot_ok=True, vision_ok=True)
        items = {i["name"]: i for i in await gui._run_precheck()}

        gui._orchestrator.ctx.robot.probe.assert_awaited_once()  # 真实探活，不是 socket 状态
        gui._orchestrator.ctx.vision.probe.assert_awaited_once()
        assert items["机器人"]["ok"] is True
        assert "探活通过" in items["机器人"]["msg"]
        assert items["视觉"]["ok"] is True
        assert "探活通过" in items["视觉"]["msg"]
        assert items["语音"]["ok"] is True

    @pytest.mark.asyncio
    async def test_robot_fail_message(self, tmp_path):
        gui = _make_gui(tmp_path, robot_ok=False, vision_ok=False)
        items = {i["name"]: i for i in await gui._run_precheck()}

        assert items["机器人"]["ok"] is False
        assert "robot_host" in items["机器人"]["msg"]  # PC 主动连机械臂：提示核对机械臂地址
        assert items["视觉"]["ok"] is False
        assert "vision_host" in items["视觉"]["msg"]

    @pytest.mark.asyncio
    async def test_probes_run_concurrently(self, tmp_path):
        """三项探活并发执行：串行要等满三项超时之和（预检按钮"卡死"的根因回归）。"""
        import time

        config = AppConfig(
            _env_file=None,
            log_dir=str(tmp_path / "logs"),
            image_dir=str(tmp_path / "images"),
            waypoint_file=str(tmp_path / "waypoints.json"),
        )
        gui = GuiServer(config)
        ctx = MagicMock()
        ctx.config = config

        async def slow_probe():
            await asyncio.sleep(0.3)
            return True

        ctx.robot.probe = AsyncMock(side_effect=slow_probe)
        ctx.vision.probe = AsyncMock(side_effect=slow_probe)
        ctx.speech.is_connected = True  # 语音快路径，不参与计时
        orchestrator = MagicMock()
        orchestrator.ctx = ctx
        gui.set_orchestrator(orchestrator)

        start = time.monotonic()
        items = await gui._run_precheck()
        elapsed = time.monotonic() - start

        assert all(i["ok"] for i in items)
        assert elapsed < 0.6  # 并发：≈0.3s；串行会是 ≈0.6s+
