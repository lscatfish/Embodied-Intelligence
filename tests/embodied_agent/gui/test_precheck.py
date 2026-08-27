# SPDX-License-Identifier: Apache-2.0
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
    ctx.ai.probe = AsyncMock(return_value=True)
    orchestrator = MagicMock()
    orchestrator.ctx = ctx
    gui.set_orchestrator(orchestrator)
    return gui


class TestPrecheck:
    @pytest.mark.asyncio
    async def test_probes_are_real_roundtrips(self, tmp_path):
        robot_probe = AsyncMock(return_value=True)
        vision_probe = AsyncMock(return_value=True)
        gui = _make_gui(tmp_path, robot_ok=True, vision_ok=True)
        gui.set_health_probes(robot_probe=robot_probe, vision_probe=vision_probe)
        items = {i["name"]: i for i in await gui.run_precheck()}

        robot_probe.assert_awaited_once()  # 真实探活，不是 socket 状态
        vision_probe.assert_awaited_once()
        assert items["机器人"]["ok"] is True
        assert "探活通过" in items["机器人"]["msg"]
        assert items["视觉"]["ok"] is True
        assert "探活通过" in items["视觉"]["msg"]
        assert items["语音"]["ok"] is True

    @pytest.mark.asyncio
    async def test_robot_fail_message(self, tmp_path):
        gui = _make_gui(tmp_path, robot_ok=False, vision_ok=False)
        items = {i["name"]: i for i in await gui.run_precheck()}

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
        ctx.ai.probe = AsyncMock(return_value=True)  # 大模型快路径，不参与计时
        orchestrator = MagicMock()
        orchestrator.ctx = ctx
        gui.set_orchestrator(orchestrator)
        gui.note_eai_box_activity()  # 盒子在线，五项全绿

        start = time.monotonic()
        items = await gui.run_precheck()
        elapsed = time.monotonic() - start

        assert all(i["ok"] for i in items)
        assert elapsed < 0.6  # 并发：≈0.3s；串行会是 ≈0.6s+

    @pytest.mark.asyncio
    async def test_precheck_and_status_bar_share_source(self, tmp_path):
        """预检与状态条同源：预检刷新共享快照后，状态条读同一快照立即一致。

        回归本次修复的核心 bug——旧实现预检跑独立 gather 且不更新状态条缓存，
        会出现"预检已连接、状态条无响应"的矛盾。同源后两者不可能不一致
        （issue #788：状态条直接读 SystemHealthMonitor 快照，预检刷新同一 monitor）。
        """
        gui = _make_gui(tmp_path, robot_ok=False, vision_ok=False)
        await gui.get_service_status()  # 状态条先探一轮：机器人/视觉离线
        bar = {i["name"]: i for i in gui.service_status_items()}
        assert bar["机器人"]["ok"] is False
        assert bar["视觉"]["ok"] is False

        # 服务恢复，用户点预检：同一 monitor 快照刷新，预检与状态条同源
        gui.set_health_probes(
            robot_probe=AsyncMock(return_value=True),
            vision_probe=AsyncMock(return_value=True),
        )
        pre = {i["name"]: i for i in await gui.run_precheck()}
        assert pre["机器人"]["ok"] is True
        assert pre["视觉"]["ok"] is True

        # 状态条读同一份快照，立即与预检一致（不再各说各话）
        bar = {i["name"]: i for i in await gui.get_service_status()}
        assert bar["机器人"]["ok"] is True
        assert bar["视觉"]["ok"] is True
