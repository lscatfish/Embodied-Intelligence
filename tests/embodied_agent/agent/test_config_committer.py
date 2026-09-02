# SPDX-License-Identifier: Apache-2.0
"""配置事务管家（issue #309）：验证 → diff → 热应用 → 全成才提交 的 interface 测试。

铁律：热应用全部成功才提交（先换内存再落盘）；任何一步失败都不留下
「磁盘新、运行时半旧」；需重启字段显式返回，不伪装成已热生效。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.config_committer import (
    ConfigApplyError,
    ConfigCommitter,
    ConfigPatchError,
    ConfigPersistError,
)


def _make_config(tmp_path, **overrides) -> AppConfig:
    return AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
        **overrides,
    )


@pytest.fixture
def env_path(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# 注释行\nAUBO_SPEECH_UNKNOWN=keepme\nROBOT_PORT=8888\n", encoding="utf-8")
    return path


@pytest.fixture
def appliers():
    return {
        "ai": AsyncMock(),
        "speech": AsyncMock(),
        "vision": AsyncMock(),
        "robot": AsyncMock(),
    }


@pytest.fixture
def committer(tmp_path, env_path, appliers):
    return ConfigCommitter(_make_config(tmp_path), env_path=env_path, appliers=appliers)


class TestPatchValidation:
    @pytest.mark.asyncio
    async def test_unknown_field_rejected_nothing_happens(self, committer, env_path, appliers):
        before = env_path.read_text(encoding="utf-8")
        with pytest.raises(ConfigPatchError):
            await committer.commit({"not_a_field": 1})
        for apply_ in appliers.values():
            apply_.assert_not_called()
        assert env_path.read_text(encoding="utf-8") == before

    @pytest.mark.asyncio
    async def test_invalid_value_rejected(self, committer, env_path):
        with pytest.raises(ConfigPatchError):
            await committer.commit({"robot_port": "abc"})
        assert "ROBOT_PORT=8888" in env_path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_bool_string_parsed_correctly(self, committer):
        """「关不掉的开关」回归：字符串 "false" 不得被 bool() 强转成 True。"""
        result = await committer.commit({"web_open": "false"})
        assert committer.config.web_open is False
        assert "web_open" in result.changed

    @pytest.mark.asyncio
    async def test_string_number_coerced_by_pydantic(self, committer):
        """字符串数字经 pydantic 候选验证正确转 float/int（替代旧 field_type 强转）。"""
        result = await committer.commit({"grip_settle_s": "0.8", "robot_port": "9999"})
        assert committer.config.grip_settle_s == pytest.approx(0.8)
        assert committer.config.robot_port == 9999
        assert set(result.changed) == {"grip_settle_s", "robot_port"}

    @pytest.mark.asyncio
    async def test_whole_patch_rejected_on_single_bad_field(self, committer, appliers):
        with pytest.raises(ConfigPatchError):
            await committer.commit({"robot_port": 9999, "bogus": 1})
        assert committer.config.robot_port == 8888  # 合法字段也不部分生效


class TestDiff:
    @pytest.mark.asyncio
    async def test_noop_patch_skips_apply_and_persist(self, committer, env_path, appliers):
        before = env_path.read_text(encoding="utf-8")
        result = await committer.commit({"robot_port": "8888"})  # 类型不同但值相等 → 无变化
        assert result.changed == ()
        assert result.restart_required == ()
        for apply_ in appliers.values():
            apply_.assert_not_called()
        assert env_path.read_text(encoding="utf-8") == before


class TestCommitOrder:
    @pytest.mark.asyncio
    async def test_peripheral_field_applied_then_persisted(self, committer, env_path, appliers):
        result = await committer.commit({"robot_host": "10.0.0.2"})
        appliers["robot"].assert_awaited_once()
        candidate = appliers["robot"].await_args.args[0]
        assert candidate.robot_host == "10.0.0.2"
        assert result.changed == ("robot_host",)
        assert result.applied == ("robot",)
        assert committer.config.robot_host == "10.0.0.2"
        assert "ROBOT_HOST=10.0.0.2" in env_path.read_text(encoding="utf-8")

    @pytest.mark.asyncio
    async def test_apply_failure_commits_nothing(self, committer, env_path, appliers):
        """热应用失败：不落盘、不换内存——磁盘与配置对象都保持旧值，失败显式。"""
        appliers["robot"].side_effect = ConnectionError("robot unreachable")
        before = env_path.read_text(encoding="utf-8")
        with pytest.raises(ConfigApplyError):
            await committer.commit({"robot_host": "10.0.0.2"})
        assert committer.config.robot_host != "10.0.0.2"
        assert env_path.read_text(encoding="utf-8") == before

    @pytest.mark.asyncio
    async def test_persist_failure_is_explicit(self, committer, appliers, monkeypatch):
        """落盘失败（热应用已成功）：显式报错「已生效但未落盘」，不静默。"""
        monkeypatch.setattr(AppConfig, "save", lambda self, path=".env": (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(ConfigPersistError):
            await committer.commit({"robot_host": "10.0.0.2"})
        appliers["robot"].assert_awaited_once()

    @pytest.mark.asyncio
    async def test_atomic_env_write_preserves_unknown_lines(self, committer, env_path):
        await committer.commit({"robot_host": "10.0.0.2"})
        content = env_path.read_text(encoding="utf-8")
        assert "# 注释行" in content
        assert "AUBO_SPEECH_UNKNOWN=keepme" in content
        assert "ROBOT_HOST=10.0.0.2" in content


class TestClassification:
    @pytest.mark.asyncio
    async def test_read_live_field_skips_appliers(self, committer, appliers):
        result = await committer.commit({"z_lower_m": 0.05})
        assert result.changed == ("z_lower_m",)
        assert result.applied == ()
        assert result.restart_required == ()
        for apply_ in appliers.values():
            apply_.assert_not_called()
        assert committer.config.z_lower_m == pytest.approx(0.05)

    @pytest.mark.asyncio
    async def test_restart_field_reported_not_applied(self, committer, appliers):
        result = await committer.commit({"web_port": 9090})
        assert result.restart_required == ("web_port",)
        assert result.applied == ()
        for apply_ in appliers.values():
            apply_.assert_not_called()
        assert committer.config.web_port == 9090  # 落盘+换内存照做，只是不伪装成热生效

    def test_every_field_classified(self):
        from embodied_agent.config_committer import FIELD_CLASSES

        assert set(AppConfig.model_fields) == set(FIELD_CLASSES)

    def test_distortion_toggle_field_classification(self):
        """畸变两开关分类（issue #670）：solve 热生效（finish 活读，与 focal 同组）、
        apply 仅 .env 重启生效（backend 构造期捕获，不伪装成热生效）。"""
        from embodied_agent.config_committer import FIELD_CLASSES

        assert FIELD_CLASSES["camera_distortion_solve"] == "live"
        assert FIELD_CLASSES["camera_distortion_apply"] == "restart"

    def test_cli_appliers_wiring_covers_apply_order(self):
        """接线锁定（issue #398）：组合根热应用表键集合 == _APPLY_ORDER，少接/多接即红。"""
        from unittest.mock import MagicMock

        from embodied_agent.cli import _build_config_appliers
        from embodied_agent.config_committer import _APPLY_ORDER

        appliers = _build_config_appliers(
            ai=MagicMock(), speech_client=MagicMock(), vision_service=MagicMock(), robot_service=MagicMock()
        )
        assert set(appliers) == set(_APPLY_ORDER)
