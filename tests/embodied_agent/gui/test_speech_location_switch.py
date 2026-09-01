# SPDX-License-Identifier: Apache-2.0
"""推理位置切换事务服务对象单测（issue #410）：脱离 HTTP，fake 只伪造 I/O 边界。

锁定的正确性语义（与 tests/gui/test_inference_location.py 的路由级锁同源）：
- 切盒子端：探测未就绪 → BOX_NOT_READY 且配置不动、本地服务不停；
  就绪 → 先 commit 后 stop（顺序）；stop 失败无害（仍 ok，msg 带提示）。
- 切 PC 端：先 start 后 commit（顺序）；start 失败 → LocalSpeechStartError，
  配置不动（仍指向盒子）；commit 失败 → 回滚停止已 start 的本地服务，
  异常原样上浮，不留「配置指向盒子 + 本地服务已起」的半事务残留（issue #1071）。
"""

from __future__ import annotations

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.config_committer import ConfigApplyError, ConfigPatchError
from embodied_agent.gui.ops.speech.location import (
    PACKAGE_SERVICE_NAMES,
    PEER_PACKAGES,
    InferenceLocationSwitcher,
    LocalSpeechStartError,
    package_for_location,
    peer_service_name_for_package,
    service_name_for_package,
)
from embodied_agent.net.speech_endpoints import SpeechEndpoints
from embodied_agent.speech.client.health_probe import SpeechHealth


def _config(tmp_path, **overrides) -> AppConfig:
    return AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
        **overrides,
    )


class _FakeLocalService:
    """本地语音服务生命周期替身：只记录调用顺序并返回预设结果，不碰进程/端口。"""

    def __init__(self, calls: list[str], *, start_result: dict | None = None, stop_result: dict | None = None):
        self._calls = calls
        self._start_result = start_result if start_result is not None else {"ok": True, "msg": "已启动"}
        self._stop_result = stop_result if stop_result is not None else {"ok": True, "msg": "已停止"}

    def start(self) -> dict:
        self._calls.append("start")
        return self._start_result

    def stop(self) -> dict:
        self._calls.append("stop")
        return self._stop_result


def _switcher(tmp_path, calls: list[str], *, probe_result: SpeechHealth, config_overrides=None, local_service=None):
    """装配切换服务对象：probe/commit/local_service 全部注入替身，调用顺序记入 calls。"""
    config = _config(tmp_path, **(config_overrides or {}))
    patches: list[dict] = []

    async def _probe(url: str) -> SpeechHealth:
        calls.append(f"probe:{url}")
        return probe_result

    async def _commit(patch) -> None:
        calls.append("commit")
        patches.append(dict(patch))
        for key, value in patch.items():
            setattr(config, key, value)

    switcher = InferenceLocationSwitcher(
        config,
        commit=_commit,
        local_service=local_service or _FakeLocalService(calls),
        probe=_probe,
    )
    return switcher, config, patches


@pytest.mark.asyncio
async def test_box_not_ready_returns_code_and_touches_nothing(tmp_path):
    calls: list[str] = []
    switcher, config, _ = _switcher(
        tmp_path, calls, probe_result=SpeechHealth(reachable=False, ready=False, msg="不可达")
    )

    result = await switcher.switch("box", "10.0.0.5")

    assert result.ok is False
    assert result.code == "BOX_NOT_READY"
    assert "不可达" in result.msg
    assert "请先在前端部署盒子端推理包" in result.msg
    assert calls == ["probe:http://10.0.0.5:8765"]
    assert config.speech_inference_location == "pc"  # 配置未变


@pytest.mark.asyncio
async def test_box_commits_then_stops_local(tmp_path):
    calls: list[str] = []
    switcher, config, patches = _switcher(
        tmp_path, calls, probe_result=SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200)
    )

    result = await switcher.switch("box", "10.0.0.5")

    assert result.ok is True
    assert result.location == "box"
    assert result.box_ip == "10.0.0.5"
    assert result.speech_url == "http://10.0.0.5:8765"
    assert result.msg == "已切换为盒子端推理"
    # 顺序锁：探测 → commit → stop
    assert calls == ["probe:http://10.0.0.5:8765", "commit", "stop"]
    assert patches == [
        {
            "speech_inference_location": "box",
            "speech_box_ip": "10.0.0.5",
            "speech_url": "http://10.0.0.5:8765",
        }
    ]
    assert config.speech_inference_location == "box"


@pytest.mark.asyncio
async def test_box_stop_failure_still_ok(tmp_path):
    """提交成功后停本地服务失败无害：配置已指向盒子，仅提示手动停止。"""
    calls: list[str] = []
    local = _FakeLocalService(calls, stop_result={"ok": False, "msg": "端口仍被占用"})
    switcher, _, _ = _switcher(
        tmp_path,
        calls,
        probe_result=SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200),
        local_service=local,
    )

    result = await switcher.switch("box", "10.0.0.5")

    assert result.ok is True
    assert "停止失败" in result.msg
    assert "端口仍被占用" in result.msg
    assert calls == ["probe:http://10.0.0.5:8765", "commit", "stop"]


@pytest.mark.asyncio
async def test_pc_starts_then_commits(tmp_path):
    calls: list[str] = []
    switcher, config, patches = _switcher(
        tmp_path,
        calls,
        probe_result=SpeechHealth(reachable=False, ready=False, msg="不应被探测"),
        config_overrides={
            "speech_inference_location": "box",
            "speech_box_ip": "10.0.0.5",
            "speech_url": "http://10.0.0.5:8765",
        },
    )

    result = await switcher.switch("pc", "")

    assert result.ok is True
    assert result.location == "pc"
    assert result.box_ip == "10.0.0.5"  # 已保存的盒子 IP 保留
    assert result.speech_url == "http://127.0.0.1:8765"
    assert result.msg == "已切换为PC 端推理"
    # 顺序锁：start → commit；PC 分支不探测盒子
    assert calls == ["start", "commit"]
    assert patches == [
        {
            "speech_inference_location": "pc",
            "speech_box_ip": "10.0.0.5",
            "speech_url": "http://127.0.0.1:8765",
        }
    ]
    assert config.speech_inference_location == "pc"


@pytest.mark.asyncio
async def test_pc_start_failure_raises_and_commits_nothing(tmp_path):
    """本地服务起不来 → LocalSpeechStartError，配置不动（仍指向盒子）。"""
    calls: list[str] = []
    local = _FakeLocalService(calls, start_result={"ok": False, "msg": "30s 内未绑定端口"})
    switcher, config, patches = _switcher(
        tmp_path,
        calls,
        probe_result=SpeechHealth(reachable=False, ready=False, msg="不应被探测"),
        config_overrides={"speech_inference_location": "box", "speech_url": "http://10.0.0.5:8765"},
        local_service=local,
    )

    with pytest.raises(LocalSpeechStartError, match="30s 内未绑定端口"):
        await switcher.switch("pc", "")

    assert calls == ["start"]
    assert patches == []
    assert config.speech_inference_location == "box"
    assert config.speech_url == "http://10.0.0.5:8765"


@pytest.mark.asyncio
async def test_pc_commit_error_rolls_back_started_service(tmp_path):
    """commit 失败回滚（issue #1071）：已 start 的本地服务被停止，异常原样上浮。"""
    calls: list[str] = []

    async def _bad_commit(patch) -> None:
        calls.append("commit")
        raise ConfigApplyError("热应用到 speech 失败")

    config = _config(
        tmp_path,
        speech_inference_location="box",
        speech_box_ip="10.0.0.5",
        speech_url="http://10.0.0.5:8765",
    )

    async def _probe(url: str) -> SpeechHealth:
        calls.append("probe")
        return SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200)

    switcher = InferenceLocationSwitcher(
        config, commit=_bad_commit, local_service=_FakeLocalService(calls), probe=_probe
    )

    with pytest.raises(ConfigApplyError, match="热应用到 speech 失败"):
        await switcher.switch("pc", "")

    # 顺序锁：start → commit（失败）→ stop（回滚）；配置不动，无双活残留
    assert calls == ["start", "commit", "stop"]
    assert config.speech_inference_location == "box"
    assert config.speech_url == "http://10.0.0.5:8765"


@pytest.mark.asyncio
async def test_pc_commit_error_rollback_stop_failure_still_raises(tmp_path):
    """回滚 stop 失败不吞原始异常：commit 异常仍上浮，路由照常翻译错误码。"""
    calls: list[str] = []

    async def _bad_commit(patch) -> None:
        calls.append("commit")
        raise ConfigApplyError("热应用到 speech 失败")

    config = _config(tmp_path, speech_inference_location="box", speech_url="http://10.0.0.5:8765")
    local = _FakeLocalService(calls, stop_result={"ok": False, "msg": "端口仍被占用"})

    async def _probe(url: str) -> SpeechHealth:
        return SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200)

    switcher = InferenceLocationSwitcher(config, commit=_bad_commit, local_service=local, probe=_probe)

    with pytest.raises(ConfigApplyError, match="热应用到 speech 失败"):
        await switcher.switch("pc", "")

    assert calls == ["start", "commit", "stop"]


@pytest.mark.asyncio
async def test_box_commit_error_propagates_and_skips_stop(tmp_path):
    """配置事务异常原样上浮（路由翻译错误码），本地服务不停。"""
    calls: list[str] = []

    async def _bad_commit(patch) -> None:
        calls.append("commit")
        raise ConfigPatchError("未知配置字段: bogus")

    config = _config(tmp_path)

    async def _probe(url: str) -> SpeechHealth:
        calls.append("probe")
        return SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200)

    switcher = InferenceLocationSwitcher(
        config, commit=_bad_commit, local_service=_FakeLocalService(calls), probe=_probe
    )

    with pytest.raises(ConfigPatchError):
        await switcher.switch("box", "10.0.0.5")

    assert calls == ["probe", "commit"]
    assert config.speech_inference_location == "pc"


@pytest.mark.asyncio
async def test_url_derived_from_injected_endpoints_single_point(tmp_path):
    """location↔URL 单点锁：切换写入的 URL 完全由注入的 SpeechEndpoints 派生。"""
    calls: list[str] = []

    async def _probe(url: str) -> SpeechHealth:
        calls.append(f"probe:{url}")
        return SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200)

    async def _commit(patch) -> None:
        calls.append("commit")
        assert patch["speech_url"] == "http://10.0.0.5:18765"

    switcher = InferenceLocationSwitcher(
        _config(tmp_path),
        commit=_commit,
        local_service=_FakeLocalService(calls),
        probe=_probe,
        endpoints=SpeechEndpoints(port=18765),
    )

    result = await switcher.switch("box", "10.0.0.5")

    assert result.speech_url == "http://10.0.0.5:18765"
    assert calls == ["probe:http://10.0.0.5:18765", "commit", "stop"]


class TestMappingTables:
    """三张映射表的唯一登记处（issue #410）：值与互反关系锁。"""

    def test_location_to_package(self):
        assert package_for_location("box") == "speech"
        assert package_for_location("pc") == "bridge"
        assert package_for_location("unknown") == "bridge"  # 未知位置按 PC 端推理

    def test_package_to_service_name_matches_deployers(self):
        from embodied_agent.gui.ops.eai_deploy import SERVICE_NAME as BRIDGE_SERVICE_NAME
        from embodied_agent.gui.ops.speech.box_deploy import SERVICE_NAME as SPEECH_SERVICE_NAME

        assert service_name_for_package("bridge") == BRIDGE_SERVICE_NAME == "eai-bridge.service"
        assert service_name_for_package("speech") == SPEECH_SERVICE_NAME == "eai-speech.service"

    def test_peer_mapping_is_inverse(self):
        for package, peer in PEER_PACKAGES.items():
            assert PEER_PACKAGES[peer] == package
        assert peer_service_name_for_package("bridge") == PACKAGE_SERVICE_NAMES["speech"]
        assert peer_service_name_for_package("speech") == PACKAGE_SERVICE_NAMES["bridge"]
