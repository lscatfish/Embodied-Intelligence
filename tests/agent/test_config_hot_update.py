"""配置热更新测试：Web 保存配置 → 服务对象运行时内存同步（不重启进程）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.speech.client import SpeechClient
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.vm_client import VmClient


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
        ai = AIClient(base_url="http://a:1/v1", model="m1", max_tokens=100, temperature=0.0)
        old_client = ai._client
        ai.apply_config(
            base_url="http://a:1/v1",
            model="m2",
            max_tokens=8000,
            temperature=0.5,
            timeout_s=120.0,
            api_key="not-needed",
        )
        assert ai._model == "m2"
        assert ai._max_tokens == 8000
        assert ai._temperature == 0.5
        assert ai._client is old_client  # 连接参数没变，不重建

    def test_base_url_change_rebuilds_client(self):
        ai = AIClient(base_url="http://a:1/v1", model="m1", max_tokens=100)
        old_client = ai._client
        ai.apply_config(
            base_url="http://b:2/v1", model="m1", max_tokens=100, temperature=0.0, timeout_s=120.0, api_key="not-needed"
        )
        assert ai._client is not old_client
        assert ai._base_url == "http://b:2/v1"


# ─── VmClient ───


class TestVmClientApplyConfig:
    @pytest.mark.asyncio
    async def test_host_change_reconnects(self, tmp_path):
        vm = VmClient(host="1.1.1.1", port=8000, image_dir=str(tmp_path))
        vm._writer = MagicMock()
        vm._writer.wait_closed = AsyncMock()
        vm.connect = AsyncMock(return_value=True)  # type: ignore[method-assign]

        await vm.apply_config(host="2.2.2.2", port=8000, timeout=5.0, image_dir=str(tmp_path))

        assert vm._host == "2.2.2.2"
        assert vm._writer is None  # 旧连接已关闭
        vm.connect.assert_awaited_once()  # 并尝试重连

    @pytest.mark.asyncio
    async def test_same_host_only_updates_scalars(self, tmp_path):
        vm = VmClient(host="1.1.1.1", port=8000, image_dir=str(tmp_path))
        vm.connect = AsyncMock()  # type: ignore[method-assign]

        await vm.apply_config(host="1.1.1.1", port=8000, timeout=9.0, image_dir=str(tmp_path))

        assert vm._timeout == 9.0
        vm.connect.assert_not_called()  # 地址没变，不动连接


# ─── RobotClient ───


class TestRobotClientApplyConfig:
    @pytest.mark.asyncio
    async def test_client_mode_disconnects_for_lazy_reconnect(self):
        robot = RobotClient(host="1.1.1.1", port=8888, mode="client")
        robot._writer = MagicMock()
        robot._writer.wait_closed = AsyncMock()

        applied = await robot.apply_config(host="2.2.2.2", port=8888)

        assert applied is True
        assert robot._host == "2.2.2.2"
        assert robot._writer is None  # 断开，下条命令锁内惰性重连

    @pytest.mark.asyncio
    async def test_server_mode_needs_restart(self):
        robot = RobotClient(host="0.0.0.0", port=8888, mode="server")
        applied = await robot.apply_config(host="0.0.0.0", port=9999)
        assert applied is False


# ─── SpeechClient ───


class TestSpeechClientApplyConfig:
    @pytest.mark.asyncio
    async def test_url_change_triggers_reconnect(self, tmp_path):
        speech = SpeechClient(base_url="http://127.0.0.1:8765", assets_dir=str(tmp_path))
        speech._connected = True
        speech._ws = AsyncMock()  # 旧连接

        await speech.apply_config("http://192.168.0.10:8765")

        assert speech._base_url == "http://192.168.0.10:8765"
        assert speech._ws is None
        assert speech.is_connected is False  # 触发重连循环接新地址

    @pytest.mark.asyncio
    async def test_same_url_noop(self, tmp_path):
        speech = SpeechClient(base_url="http://127.0.0.1:8765", assets_dir=str(tmp_path))
        ws = AsyncMock()
        speech._ws = ws
        await speech.apply_config("http://127.0.0.1:8765")
        assert speech._ws is ws  # 连接不动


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


# ─── AgentOrchestrator.apply_config 编排 ───


class TestOrchestratorApplyConfig:
    def _make_orch(self, tmp_path) -> AgentOrchestrator:
        config = _make_config(tmp_path)
        ctx = AgentContext(
            config=config,
            speech=AsyncMock(),
            vision=AsyncMock(),
            robot=AsyncMock(),
            ai=MagicMock(),
            world=MagicMock(),
            evidence=MagicMock(),
            transform=CoordinateTransform(config),
        )
        return AgentOrchestrator(ctx)

    @pytest.mark.asyncio
    async def test_compensation_keys_sync_transform_offset(self, tmp_path):
        orch = self._make_orch(tmp_path)
        orch.ctx.config.compensation_dx = 0.01
        orch.ctx.robot.apply_config = AsyncMock(return_value=True)

        restart = await orch.apply_config({"compensation_dx"})

        assert orch.ctx.transform.offset["dx"] == 0.01
        assert restart == []

    @pytest.mark.asyncio
    async def test_offset_untouched_without_compensation_keys(self, tmp_path):
        orch = self._make_orch(tmp_path)
        orch.ctx.transform.set_offset(0.05, 0.06, 0.07, 8.0)
        orch.ctx.robot.apply_config = AsyncMock(return_value=True)

        restart = await orch.apply_config({"ai_max_tokens"})

        assert orch.ctx.transform.offset == {"dx": 0.05, "dy": 0.06, "dz": 0.07, "dr": 8.0}
        assert restart == []

    @pytest.mark.asyncio
    async def test_structural_keys_reported_for_restart(self, tmp_path):
        orch = self._make_orch(tmp_path)
        orch.ctx.robot.apply_config = AsyncMock(return_value=True)

        restart = await orch.apply_config({"robot_mode", "web_port", "ai_model"})

        assert "robot_mode" in restart
        assert "web_port" in restart
        assert "ai_model" not in restart
