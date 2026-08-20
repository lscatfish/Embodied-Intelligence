"""服务状态条聚合测试：五项服务探活聚合、EAI_BOX 被动心跳、短缓存。

接缝：GuiServer.get_service_status() 直接调用（同 test_precheck.py 模式）
+ GET /api/service_status 路由层（同 test_routes.py 模式）。
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


def _make_gui(
    tmp_path,
    *,
    robot_ok: bool = True,
    vision_ok: bool = True,
    speech_connected: bool = True,
    ai_ok: bool = True,
) -> GuiServer:
    """构造 GuiServer + mock orchestrator（各服务 probe 返回值可配）。"""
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


class TestEaiBoxPassiveHeartbeat:
    """EAI_BOX 被动探活：>10s 无推送判失联。"""

    @pytest.mark.asyncio
    async def test_never_seen_is_offline(self, tmp_path):
        gui = _make_gui(tmp_path)
        items = {i["name"]: i for i in await gui.get_service_status()}
        assert items["EAI_BOX"]["ok"] is False
        assert "尚未收到" in items["EAI_BOX"]["msg"]

    @pytest.mark.asyncio
    async def test_stale_heartbeat_is_offline(self, tmp_path):
        gui = _make_gui(tmp_path)
        gui._health_monitor.record_heartbeat("eai_box", seen_at=time.monotonic() - 30)  # 30s 前的心跳
        items = {i["name"]: i for i in await gui.get_service_status()}
        assert items["EAI_BOX"]["ok"] is False
        assert "未收到盒子推送" in items["EAI_BOX"]["msg"]


class TestStatusCache:
    """状态缓存与看门狗：get_service_status 只读缓存（后台循环探活），不重复探活。"""

    @pytest.mark.asyncio
    async def test_repeated_calls_read_cache_without_reprobe(self, tmp_path):
        gui = _make_gui(tmp_path)
        await gui.get_service_status()
        await gui.get_service_status()
        gui._orchestrator.ctx.robot.probe.assert_awaited_once()  # 仅首次同步探活

    @pytest.mark.asyncio
    async def test_box_activity_flips_display_immediately(self, tmp_path):
        """盒子推送即存活证据：显示中的离线立即翻绿，且不重探其他服务。"""
        gui = _make_gui(tmp_path)
        items = {i["name"]: i for i in await gui.get_service_status()}
        assert items["EAI_BOX"]["ok"] is False

        gui.note_eai_box_activity()
        items = {i["name"]: i for i in await gui.get_service_status()}

        assert items["EAI_BOX"]["ok"] is True
        assert items["EAI_BOX"]["msg"] == "心跳恢复"
        gui._orchestrator.ctx.robot.probe.assert_awaited_once()  # 未重探


class TestDebounce:
    """防抖：连续失败 ≥2 次才标离线；一次成功立即恢复在线。"""

    @pytest.mark.asyncio
    async def test_single_failure_keeps_online_display(self, tmp_path):
        gui = _make_gui(tmp_path)
        await gui.get_service_status()  # 全部在线

        gui._orchestrator.ctx.robot.probe = AsyncMock(return_value=False)
        await gui._probe_services_once()  # 第一次失败
        items = {i["name"]: i for i in gui._status_items}
        assert items["机器人"]["ok"] is True  # 单次抖动不翻转
        assert "复核中" in items["机器人"]["msg"]

        await gui._probe_services_once()  # 第二次失败 → 标离线
        items = {i["name"]: i for i in gui._status_items}
        assert items["机器人"]["ok"] is False

    @pytest.mark.asyncio
    async def test_single_success_recovers_immediately(self, tmp_path):
        gui = _make_gui(tmp_path, robot_ok=False)
        await gui.get_service_status()
        await gui._probe_services_once()  # 凑满两次失败，确认离线
        items = {i["name"]: i for i in gui._status_items}
        assert items["机器人"]["ok"] is False

        gui._orchestrator.ctx.robot.probe = AsyncMock(return_value=True)
        await gui._probe_services_once()
        items = {i["name"]: i for i in gui._status_items}
        assert items["机器人"]["ok"] is True  # 一次成功立即翻绿


class TestProbeIsolation:
    """每路探活隔离：一路抛异常只降级该项，其余照常更新缓存（候选③根因修复）。"""

    @pytest.mark.asyncio
    async def test_one_probe_raising_does_not_freeze_others(self, tmp_path):
        gui = _make_gui(tmp_path)  # 初始全在线
        await gui.get_service_status()

        # 视觉探活抛异常（如半开连接超时）；机器人/大模型仍正常
        gui._orchestrator.ctx.vision.probe = AsyncMock(side_effect=ConnectionError("半开"))
        gui._orchestrator.ctx.robot.probe = AsyncMock(return_value=True)
        await gui._probe_services_once()  # 第一次失败：防抖保持"复核中"
        await gui._probe_services_once()  # 第二次失败：越过阈值标离线

        items = {i["name"]: i for i in gui._status_items}
        # 异常项标离线，其余照常在线——缓存未被整轮丢弃
        assert items["视觉"]["ok"] is False
        assert "半开" in items["视觉"]["msg"]
        assert items["机器人"]["ok"] is True
        assert items["大模型"]["ok"] is True

    @pytest.mark.asyncio
    async def test_cache_updates_every_round_despite_exception(self, tmp_path):
        """持续异常下缓存每轮都刷新（不再定格在启动时刻）。"""
        gui = _make_gui(tmp_path)
        gui._orchestrator.ctx.ai.probe = AsyncMock(side_effect=RuntimeError("boom"))
        await gui._probe_services_once()
        first = gui._status_items
        assert first is not None  # 即便 ai 异常，缓存也写入

        gui._orchestrator.ctx.robot.probe = AsyncMock(return_value=False)
        await gui._probe_services_once()
        items = {i["name"]: i for i in gui._status_items}
        assert items["大模型"]["ok"] is False  # ai 仍异常态
        # 机器人本轮新失败（首次，防抖保持在线显示"复核中"）
        assert "复核中" in items["机器人"]["msg"]


class TestServiceStatusRoute:
    """GET /api/service_status 路由接缝。"""

    def test_route_returns_five_items(self, tmp_path):
        gui = _make_gui(tmp_path)
        app = FastAPI()
        app.include_router(
            create_router(
                gui,
                gui.config,
                calibration=MagicMock(),
                camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
            )
        )
        resp = TestClient(app).get("/api/service_status")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert [i["name"] for i in items] == ["机器人", "视觉", "语音", "EAI_BOX", "大模型"]


class TestHealthSnapshotPushOnChange:
    """health.socket 推送只做变化推送（issue #322）：缓存每轮刷新，推送只在 ok 翻转。"""

    @pytest.mark.asyncio
    async def test_emit_only_when_ok_flips(self, tmp_path):
        gui = _make_gui(tmp_path)
        emitted: list[str] = []
        gui._emit = lambda event, data: emitted.append(event)
        health_emits = [event for event in emitted if event == "health.snapshot"]

        await gui.get_service_status()  # 首轮建立基线：不推送
        assert health_emits == []

        gui._orchestrator.ctx.robot.probe = AsyncMock(return_value=False)
        await gui._probe_services_once()  # 第一次失败：防抖保持在线，ok 未翻转
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == []
        assert gui._status_items is not None  # 缓存仍每轮刷新

        await gui._probe_services_once()  # 第二次失败：ok 翻转离线 → 推送一次
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == ["health.snapshot"]

        await gui._probe_services_once()  # 持续离线：无新翻转不再推
        health_emits = [event for event in emitted if event == "health.snapshot"]
        assert health_emits == ["health.snapshot"]
