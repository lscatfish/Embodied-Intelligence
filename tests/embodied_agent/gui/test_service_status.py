# SPDX-License-Identifier: Apache-2.0
"""服务状态条聚合测试：五项服务聚合装配、盒子推送接线、路由接缝、变化推送门控。

接缝：GuiServer.get_service_status() 直接调用（同 test_precheck.py 模式）
+ GET /api/service_status 路由层（同 test_routes.py 模式）。

防抖/心跳超龄/单探活隔离的数值语义归 SystemHealthMonitor 单一拥有，
由 test_health_monitor.py 单元层锁定，本文件不再于聚合层重断（只锁接线）。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from embodied_agent.config import AppConfig
from embodied_agent.gui.server import GuiServer


def _make_gui(
    tmp_path,
    *,
    robot_ok: bool = True,
    vision_ok: bool = True,
    speech_connected: bool = True,
    ai_ok: bool = True,
    emit=None,
) -> GuiServer:
    """构造 GuiServer + mock orchestrator（各服务 probe 返回值可配）。

    默认探活经 set_orchestrator 从 ctx 适配（ctx.robot.probe 等）；需要换绑/断言
    探活 mock 的测试用 gui.set_health_probes(...) 显式覆写（issue #788 公开 seam）。
    """
    config = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = GuiServer(config, emit=emit)
    ctx = MagicMock()
    ctx.config = config
    ctx.robot.probe = AsyncMock(return_value=robot_ok)
    ctx.vision.probe = AsyncMock(return_value=vision_ok)
    ctx.speech.is_connected = speech_connected
    ctx.ai.probe = AsyncMock(return_value=ai_ok)
    orchestrator = MagicMock()
    orchestrator.ctx = ctx
    gui.set_orchestrator(orchestrator)
    return gui


class TestServiceStatusAggregation:
    """五项服务聚合：名称、顺序、在线/离线映射。"""

    @pytest.mark.asyncio
    async def test_all_online(self, tmp_path):
        gui = _make_gui(tmp_path)
        gui.note_eai_box_activity()  # 盒子存活证据
        items = {i["name"]: i for i in await gui.get_service_status()}

        assert [i["name"] for i in await gui.get_service_status()] == ["机器人", "视觉", "语音", "EAI_BOX", "大模型"]
        assert items["机器人"]["ok"] is True
        assert items["视觉"]["ok"] is True
        assert items["语音"]["ok"] is True
        assert items["EAI_BOX"]["ok"] is True
        assert items["大模型"]["ok"] is True

    @pytest.mark.asyncio
    async def test_agent_not_running(self, tmp_path):
        config = AppConfig(
            _env_file=None,
            log_dir=str(tmp_path / "logs"),
            image_dir=str(tmp_path / "images"),
            waypoint_file=str(tmp_path / "waypoints.json"),
        )
        gui = GuiServer(config)  # 不注入 orchestrator
        items = await gui.get_service_status()
        assert len(items) == 5
        assert all(i["ok"] is False for i in items)
        assert all("Agent 未启动" in i["msg"] for i in items)

    @pytest.mark.asyncio
    async def test_ai_offline_msg_contains_base_url(self, tmp_path):
        gui = _make_gui(tmp_path, ai_ok=False)
        items = {i["name"]: i for i in await gui.get_service_status()}
        assert items["大模型"]["ok"] is False
        assert "不可达" in items["大模型"]["msg"]


class TestStatusCache:
    """状态缓存与看门狗：盒子推送立即翻绿的接线（不重探其他服务）。"""

    @pytest.mark.asyncio
    async def test_box_activity_flips_display_immediately(self, tmp_path):
        """盒子推送即存活证据：显示中的离线立即翻绿，且不重探其他服务。"""
        robot_probe = AsyncMock(return_value=True)
        gui = _make_gui(tmp_path)
        gui.set_health_probes(robot_probe=robot_probe)
        items = {i["name"]: i for i in await gui.get_service_status()}
        assert items["EAI_BOX"]["ok"] is False

        gui.note_eai_box_activity()
        items = {i["name"]: i for i in await gui.get_service_status()}

        assert items["EAI_BOX"]["ok"] is True
        assert items["EAI_BOX"]["msg"] == "心跳恢复"
        robot_probe.assert_awaited_once()  # 未重探


class TestServiceStatusRoute:
    """GET /api/service_status 路由接缝。"""

    def test_route_returns_five_items(self, tmp_path, make_app):
        gui = _make_gui(tmp_path)
        resp = TestClient(make_app(gui, gui.config, calibration=MagicMock())).get("/api/service_status")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert [i["name"] for i in items] == ["机器人", "视觉", "语音", "EAI_BOX", "大模型"]


class TestHealthSnapshotPushOnChange:
    """health.socket 推送只做变化推送（issue #322）：快照每轮刷新，推送只在 ok 翻转。"""

    @pytest.mark.asyncio
    async def test_emit_only_when_ok_flips(self, tmp_path):
        emitted: list[str] = []
        gui = _make_gui(tmp_path, emit=lambda event, data: emitted.append(event))
        health_emits = [event for event in emitted if event == "health.snapshot"]

        await gui.get_service_status()  # 首轮建立基线：不推送
        assert health_emits == []

        gui.set_health_probes(robot_probe=AsyncMock(return_value=False))
        await gui.probe_services_once()  # 第一次失败：防抖保持在线，ok 未翻转
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == []
        assert gui.service_status_items()  # 快照仍每轮刷新

        await gui.probe_services_once()  # 第二次失败：ok 翻转离线 → 推送一次
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == ["health.snapshot"]

        await gui.probe_services_once()  # 持续离线：无新翻转不再推
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == ["health.snapshot"]
