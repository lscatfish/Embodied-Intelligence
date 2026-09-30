# SPDX-License-Identifier: Apache-2.0
"""配置热更新测试：Web 保存配置 → 服务对象运行时内存同步（不重启进程）。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.speech.client.client import SpeechClient
from embodied_agent.vision.vm.client import VmClient


def _make_config(tmp_path, **overrides) -> AppConfig:
    return AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
        **overrides,
    )


# ─── AIClient ───


class TestAIClientApplyConfig:
    def test_scalars_updated_without_rebuild(self):
        # timeout_s 显式对齐 apply_config，不耦合构造默认值
        ai = AIClient(base_url="http://a:1/v1", model="m1", max_tokens=100, temperature=0.0, timeout_s=120.0)
        gen = ai.client_generation
        ai.apply_config(
            base_url="http://a:1/v1",
            model="m2",
            max_tokens=8000,
            temperature=0.5,
            timeout_s=120.0,
            api_key="not-needed",
        )
        assert ai.model_name == "m2"
        assert ai.max_tokens == 8000
        assert ai.temperature == 0.5
        assert ai.client_generation == gen  # 连接参数没变，不重建

    def test_base_url_change_rebuilds_client(self):
        ai = AIClient(base_url="http://a:1/v1", model="m1", max_tokens=100)
        gen = ai.client_generation
        ai.apply_config(
            base_url="http://b:2/v1", model="m1", max_tokens=100, temperature=0.0, timeout_s=120.0, api_key="not-needed"
        )
        assert ai.client_generation == gen + 1  # 连接参数变化 → 重建
        assert ai.base_url == "http://b:2/v1"


# ─── VmClient ───


class TestVmClientApplyConfig:
    @pytest.mark.asyncio
    async def test_host_change_reconnects(self, tmp_path):
        vm = VmClient(host="1.1.1.1", port=8000, image_dir=str(tmp_path))
        old_writer = MagicMock()
        old_writer.close = MagicMock()
        old_writer.wait_closed = AsyncMock()
        attempts: list[tuple[str, int]] = []

        async def _fake_open_connection(host, port):
            attempts.append((host, port))
            if len(attempts) == 2:
                raise OSError("重连失败")
            return MagicMock(), old_writer

        with patch("embodied_agent.net.tcp_line_client.asyncio.open_connection", side_effect=_fake_open_connection):
            await vm.connect()
            assert vm.is_connected is True

            await vm.apply_config(host="2.2.2.2", port=8000, timeout=5.0, image_dir=str(tmp_path))

        assert vm.host == "2.2.2.2"
        assert vm.is_connected is False  # 旧连接已关闭；重连失败（connect 软失败）
        assert old_writer.wait_closed.await_count == 1  # 旧连接已关闭
        assert attempts == [("1.1.1.1", 8000), ("2.2.2.2", 8000)]  # 并尝试重连新地址

    @pytest.mark.asyncio
    async def test_same_host_only_updates_scalars(self, tmp_path):
        vm = VmClient(host="1.1.1.1", port=8000, image_dir=str(tmp_path))

        with patch("embodied_agent.net.tcp_line_client.asyncio.open_connection") as open_mock:
            await vm.apply_config(host="1.1.1.1", port=8000, timeout=9.0, image_dir=str(tmp_path))

        assert vm.timeout == 9.0
        open_mock.assert_not_called()  # 地址没变，不动连接


# ─── RobotClient ───


class TestRobotClientApplyConfig:
    @pytest.mark.asyncio
    async def test_disconnects_for_lazy_reconnect(self):
        robot = RobotClient(host="1.1.1.1", port=8888)
        old_writer = MagicMock()
        old_writer.close = MagicMock()
        old_writer.wait_closed = AsyncMock()
        with patch(
            "embodied_agent.net.tcp_line_client.asyncio.open_connection", return_value=(MagicMock(), old_writer)
        ):
            await robot.establish()
        assert robot.is_connected is True

        applied = await robot.apply_config(host="2.2.2.2", port=8888)

        assert applied is True
        assert robot.host == "2.2.2.2"
        assert robot.is_connected is False  # 断开，下条命令锁内惰性重连
        assert old_writer.wait_closed.await_count == 1  # 旧连接已关闭


# ─── SpeechClient ───


class _StickyWS:
    """模拟持续在线的伪 WebSocket：迭代阻塞直到 close 释放（预置旧连接，经 connect_once 公开驱动）。"""

    def __init__(self):
        self.closed = False
        self._released = asyncio.Event()

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._released.wait()
        raise StopAsyncIteration

    async def close(self):
        self.closed = True
        self._released.set()


class TestSpeechClientApplyConfig:
    @pytest.mark.asyncio
    async def test_url_change_triggers_reconnect(self, tmp_path):
        speech = SpeechClient(base_url="http://127.0.0.1:8765", assets_dir=str(tmp_path))
        old_ws = _StickyWS()
        with patch("embodied_agent.speech.client.client.websockets.connect", AsyncMock(return_value=old_ws)):
            ok = await speech.connect_once()
        assert ok is True
        assert speech.ws is old_ws  # 旧连接已建立

        await speech.apply_config("http://192.168.0.10:8765")

        assert speech.base_url == "http://192.168.0.10:8765"
        assert speech.ws is None  # 旧连接已关闭
        assert speech.is_connected is False  # 触发重连循环接新地址
        await speech.disconnect()  # 收口后台 listen 任务

    @pytest.mark.asyncio
    async def test_same_url_noop(self, tmp_path):
        speech = SpeechClient(base_url="http://127.0.0.1:8765", assets_dir=str(tmp_path))
        old_ws = _StickyWS()
        with patch("embodied_agent.speech.client.client.websockets.connect", AsyncMock(return_value=old_ws)):
            ok = await speech.connect_once()
        assert ok is True
        assert speech.ws is old_ws

        await speech.apply_config("http://127.0.0.1:8765")
        assert speech.ws is old_ws  # 连接不动
        await speech.disconnect()  # 收口后台 listen 任务


# ─── AppConfig.save：保留未知行与注释 ───


class TestConfigSave:
    def test_save_preserves_unknown_lines_and_comments(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text(
            "# 语音子系统配置\nAUBO_SPEECH_ASR_IDLE_UNLOAD_S=0\nAI_MAX_TOKENS=7000\n\nROBOT_HOST=10.0.0.1\n",
            encoding="utf-8",
        )
        config = _make_config(tmp_path, ai_max_tokens=8000, robot_host="10.0.0.1")
        config.save(env_path)

        content = env_path.read_text(encoding="utf-8")
        assert "AI_MAX_TOKENS=8000" in content  # 已知字段被更新
        assert "AI_MAX_TOKENS=7000" not in content
        assert "# 语音子系统配置" in content  # 注释保留
        assert "AUBO_SPEECH_ASR_IDLE_UNLOAD_S=0" in content  # 未知行保留
        assert "ROBOT_HOST=10.0.0.1" in content  # 已知字段值与 config 一致，原样保留

    def test_save_appends_missing_keys(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text("ROBOT_HOST=10.0.0.1\n", encoding="utf-8")
        config = _make_config(tmp_path, robot_host="10.0.0.1", ai_max_tokens=8000)
        config.save(env_path)

        content = env_path.read_text(encoding="utf-8")
        assert "ROBOT_HOST=10.0.0.1" in content
        assert "AI_MAX_TOKENS=8000" in content  # 缺失字段追加到末尾


# ─── AgentOrchestrator ───


class TestExternalOperationGuard:
    def _make_orch(self, tmp_path) -> AgentOrchestrator:
        config = _make_config(tmp_path)
        ctx = AgentContext(
            config=config,
            speech=AsyncMock(),
            announcer=AsyncMock(),
            vision=AsyncMock(),
            robot=AsyncMock(),
            motion=MagicMock(),
            ai=MagicMock(),
            workspace=MagicMock(),
            evidence=MagicMock(),
            stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        )
        return AgentOrchestrator(ctx)

    @pytest.mark.asyncio
    async def test_external_placement_session_blocks_normal_task_and_routes_stop_to_safe_cancel(self, tmp_path):
        orch = self._make_orch(tmp_path)
        cancel = AsyncMock(return_value={})
        orch.set_external_operation_guard(is_busy=lambda: True, cancel=cancel)

        await orch.handle_text_command("开始任务二")
        assert orch.state is AgentState.IDLE
        assert orch.current_task is None

        await orch.handle_text_command("停止")
        cancel.assert_awaited_once()
