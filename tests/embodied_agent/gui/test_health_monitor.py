# SPDX-License-Identifier: Apache-2.0
"""统一健康监控深模块的公开接口测试。

经描述符表装配探活（issue #814）：接口断言只锁公开面，不锁 `_refresh_once` 分支结构；
防抖/decisive 轮隔离/看门狗/被动心跳/迁移日志语义逐位保持。
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.health import ProbeDescriptor, ServiceId, SystemHealthMonitor
from embodied_agent.speech.client.health_probe import make_speech_probe


class _Probes:
    """健康探活的显式注入替身（issue #398）：probe 属性可中途换绑，模拟设备掉线/恢复。"""

    def __init__(
        self, *, robot_ok: bool = True, vision_ok: bool = True, speech_connected: bool = True, ai_ok: bool = True
    ):
        self.robot_probe = AsyncMock(return_value=robot_ok)
        self.vision_probe = AsyncMock(return_value=vision_ok)
        self.ai_probe = AsyncMock(return_value=ai_ok)
        self.speech_connected = speech_connected


def _monitor(probes: _Probes, *, config: AppConfig, health_client=None, **kwargs) -> SystemHealthMonitor:
    """经描述符表装配显式注入探活：测试中换绑 probes.* 即对监控器生效（lambda 迟绑定）。

    speech 走 `make_speech_probe` 适配器（WS 捷径 + HTTP 兜底语义在 speech 模块）；
    `health_client` 注入适配器作为受控 http client fake（None 时适配器惰性创建）；
    `close=` 钩子注册进描述符，锁 monitor.close() 连带释放适配器 client。
    """
    speech_probe = make_speech_probe(lambda: probes.speech_connected, url=config.speech_url, client=health_client)
    probes_map: dict[ServiceId, ProbeDescriptor] = {
        "robot": ProbeDescriptor(
            "active_probe",
            lambda: probes.robot_probe(),
            ok_message="已连接（GETPOSE 探活通过）",
            fail_message="未连接（PC 主动连机械臂，核对 robot_host:robot_port 与臂上 Lua 服务端脚本）",
        ),
        "vision": ProbeDescriptor(
            "active_probe",
            lambda: probes.vision_probe(),
            ok_message="已连接（探活通过）",
            fail_message="未连接（无法与 VisionMaster 通信，核对 vision_host:vision_port 与 VM 服务）",
        ),
        "ai": ProbeDescriptor(
            "active_probe",
            lambda: probes.ai_probe(),
            ok_message="已连接",
            fail_message=f"不可达（{config.ai_base_url}）",
        ),
        "speech": ProbeDescriptor("connection", speech_probe, close=speech_probe.close),
    }
    return SystemHealthMonitor(probes=probes_map, **kwargs)


@pytest.mark.asyncio
async def test_refresh_returns_typed_snapshot_and_legacy_compatible_items(tmp_path):
    """统一快照使用稳定 ID，对现有 REST 仍输出 name/ok/msg。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    monitor = _monitor(_Probes(), config=config)
    monitor.record_heartbeat("eai_box")

    snapshot = await monitor.refresh(decisive=True)

    assert [item.service_id for item in snapshot.items] == ["robot", "vision", "speech", "eai_box", "ai"]
    assert snapshot.legacy_items() == [
        {"name": "机器人", "ok": True, "msg": "已连接（GETPOSE 探活通过）"},
        {"name": "视觉", "ok": True, "msg": "已连接（探活通过）"},
        {"name": "语音", "ok": True, "msg": "已连接"},
        {"name": "EAI_BOX", "ok": True, "msg": "心跳 0s 前"},
        {"name": "大模型", "ok": True, "msg": "已连接"},
    ]
    assert all(item.checked_at for item in snapshot.items)
    assert all(item.latency_ms >= 0 for item in snapshot.items)


@pytest.mark.asyncio
async def test_refresh_debounces_failures_and_recovers_on_first_success(tmp_path):
    """后台探活连续两次失败才离线，一次成功立即恢复并保留最后健康时间。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    monitor = _monitor(probes, config=config)
    initial = await monitor.refresh()
    initial_robot = initial.items[0]

    probes.robot_probe = AsyncMock(return_value=False)
    first_failure = (await monitor.refresh()).items[0]
    second_failure = (await monitor.refresh()).items[0]

    assert first_failure.ok is True
    assert "复核中" in first_failure.message
    assert first_failure.consecutive_failures == 1
    assert first_failure.last_healthy_at == initial_robot.last_healthy_at
    assert second_failure.ok is False
    assert second_failure.consecutive_failures == 2
    assert second_failure.last_healthy_at == initial_robot.last_healthy_at

    probes.robot_probe = AsyncMock(return_value=True)
    recovered = (await monitor.refresh()).items[0]
    assert recovered.ok is True
    assert recovered.consecutive_failures == 0
    assert recovered.last_healthy_at is not None


@pytest.mark.asyncio
async def test_concurrent_refresh_calls_share_one_probe_round(tmp_path):
    """并发刷新共享同一轮真实探活，不向外设重复发命令。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_robot_probe():
        entered.set()
        await release.wait()
        return True

    probes.robot_probe = AsyncMock(side_effect=_slow_robot_probe)
    monitor = _monitor(probes, config=config)

    first = asyncio.create_task(monitor.refresh())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    second = asyncio.create_task(monitor.refresh())
    await asyncio.sleep(0)
    release.set()
    first_snapshot, second_snapshot = await asyncio.gather(first, second)

    assert first_snapshot is second_snapshot
    assert probes.robot_probe.await_count == 1
    assert probes.vision_probe.await_count == 1
    assert probes.ai_probe.await_count == 1


@pytest.mark.asyncio
async def test_speech_disconnected_falls_back_to_existing_health_endpoint(tmp_path):
    """语音 WS 断开时复用既有 `/health`，不要求语音服务增加接口。"""
    config = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        speech_url="http://speech-box:8765",
    )
    response = MagicMock(status_code=200)
    response.json.return_value = {"ready": True, "checks": {"asr": True, "tts": True}}
    health_client = MagicMock()
    health_client.get.return_value = response
    monitor = _monitor(
        _Probes(speech_connected=False),
        config=config,
        health_client=health_client,
    )

    snapshot = await monitor.refresh(decisive=True)

    speech = snapshot.items[2]
    assert speech.ok is True
    assert speech.message == "已就绪"
    assert speech.evidence_source == "connection"
    health_client.get.assert_called_once_with("http://speech-box:8765/health", timeout=2.0)
    await monitor.close()
    # 锁 close 接线（issue #814）：monitor.close() 经描述符 close 钩子释放适配器 httpx client
    health_client.close.assert_called_once_with()


@pytest.mark.asyncio
async def test_health_transition_logs_only_confirmed_state_changes(tmp_path):
    """稳定探活不刷屏；确认离线和恢复各记录一次结构化迁移。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    logger = MagicMock()
    monitor = _monitor(probes, config=config, logger=logger)
    await monitor.refresh()

    probes.robot_probe = AsyncMock(return_value=False)
    await monitor.refresh()
    assert logger.log.call_count == 0  # 第一次失败仅抖动
    await monitor.refresh()
    assert logger.log.call_count == 1
    assert logger.log.call_args.args[:2] == ("health", "transition")
    assert '"service_id": "robot"' in logger.log.call_args.args[2]

    probes.robot_probe = AsyncMock(return_value=True)
    await monitor.refresh()
    assert logger.log.call_count == 2
    assert '"to": "healthy"' in logger.log.call_args.args[2]


@pytest.mark.asyncio
async def test_start_is_idempotent_and_close_stops_watchdog(tmp_path):
    """看门狗只启动一次；关闭后不再产生探活调用。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    monitor = _monitor(
        probes,
        config=config,
        healthy_interval_s=0.01,
        degraded_interval_s=0.01,
    )
    second_probe_started = asyncio.Event()
    original_probe = probes.robot_probe
    probe_count = 0

    async def _record_probe():
        nonlocal probe_count
        probe_count += 1
        if probe_count >= 2:
            second_probe_started.set()
        return await original_probe()

    probes.robot_probe = AsyncMock(side_effect=_record_probe)

    await monitor.start()
    await monitor.start()
    await asyncio.wait_for(second_probe_started.wait(), timeout=1.0)
    assert probes.robot_probe.await_count >= 2

    await monitor.close()
    count_after_close = probes.robot_probe.await_count
    await asyncio.sleep(0.03)
    assert probes.robot_probe.await_count == count_after_close
    await monitor.close()


@pytest.mark.asyncio
async def test_eai_box_heartbeat_immediately_recovers_and_publishes(tmp_path):
    """被动心跳恢复不等待下一轮看门狗，并复用同一迁移日志与推送出口。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    logger = MagicMock()
    on_change = MagicMock()
    monitor = _monitor(
        _Probes(),
        config=config,
        logger=logger,
        on_change=on_change,
    )
    snapshot = await monitor.refresh(decisive=True)
    assert snapshot.items[3].ok is False
    logger.reset_mock()
    on_change.reset_mock()

    monitor.record_heartbeat("eai_box")

    recovered = monitor.snapshot().items[3]
    assert recovered.ok is True
    assert recovered.message == "心跳恢复"
    assert recovered.consecutive_failures == 0
    assert '"to": "healthy"' in logger.log.call_args.args[2]
    on_change.assert_called_once_with(monitor.snapshot())

    logger.reset_mock()
    on_change.reset_mock()
    monitor.record_heartbeat("eai_box")
    logger.log.assert_not_called()
    on_change.assert_not_called()


@pytest.mark.asyncio
async def test_observer_failure_does_not_break_health_refresh(tmp_path):
    """Socket 推送等观察者失败不能破坏健康状态的单一发布流程。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    logger = MagicMock()
    monitor = _monitor(
        _Probes(),
        config=config,
        logger=logger,
        on_change=MagicMock(side_effect=RuntimeError("socket closed")),
    )

    snapshot = await monitor.refresh(decisive=True)

    assert len(snapshot.items) == 5
    assert monitor.snapshot() is snapshot
    assert logger.log.call_args.args[:2] == ("health", "publish_error")


@pytest.mark.asyncio
async def test_probe_exception_degrades_only_that_service(tmp_path):
    """单路探活抛异常只降级该项（active_probe 型报"无响应"），其余照常在线、快照不被整轮丢弃。

    原 test_service_status.py TestProbeIsolation 的单元层归宿（PR #1974 评审 P1）：
    锁 health.py `_timed` 的 except 结果转 BaseException 分支，与观察者失败
    （on_change 推送异常）是两条不同生产分支。
    """
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    monitor = _monitor(probes, config=config)
    await monitor.refresh()  # 基线全在线
    probes.vision_probe = AsyncMock(side_effect=ConnectionError("半开连接"))

    first = await monitor.refresh()  # 首次失败：防抖保持"复核中"
    assert first.items[1].ok is True
    assert "复核中" in first.items[1].message

    second = await monitor.refresh()  # 第二次失败：越过防抖阈值标离线
    vision = second.items[1]
    assert vision.ok is False
    assert "无响应" in vision.message
    assert "半开连接" in vision.message
    # 异常项不连坐：其余服务照常在线，快照照常发布
    assert second.items[0].ok is True  # robot
    assert second.items[4].ok is True  # ai
    assert second is monitor.snapshot()


@pytest.mark.asyncio
async def test_stale_eai_box_heartbeat_is_offline(tmp_path):
    """超龄心跳（>10s 无推送）判失联并报超龄文案（PR #1974 评审 P2）。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    monitor = _monitor(_Probes(), config=config)
    monitor.record_heartbeat("eai_box", seen_at=time.monotonic() - 30)  # 30s 前的心跳

    item = (await monitor.refresh(decisive=True)).items[3]

    assert item.ok is False
    assert item.message == "超过 10s 未收到盒子推送"


@pytest.mark.asyncio
async def test_decisive_precheck_does_not_share_watchdog_round(tmp_path):
    """手动预检撞上在飞看门狗轮时单独跑一轮：不继承防抖结果（issue #322 单飞不串味）。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    probes = _Probes()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_probe():
        entered.set()
        await release.wait()
        return True

    probes.robot_probe = AsyncMock(side_effect=_slow_probe)
    monitor = _monitor(probes, config=config)
    watchdog_round = asyncio.create_task(monitor.refresh())  # 非 decisive 在飞轮
    await asyncio.wait_for(entered.wait(), timeout=1.0)

    probes.robot_probe = AsyncMock(return_value=False)  # 在飞轮期间机器人掉线
    precheck = asyncio.create_task(monitor.refresh(decisive=True))
    await asyncio.sleep(0)
    release.set()
    watchdog_snapshot, precheck_snapshot = await asyncio.gather(watchdog_round, precheck)

    assert watchdog_snapshot.items[0].ok is True  # 在飞轮按探活实况（True）出结果
    precheck_robot = precheck_snapshot.items[0]
    assert precheck_robot.ok is False  # decisive 不走防抖：本轮失败即离线
    assert precheck_robot.consecutive_failures == 2


@pytest.mark.asyncio
async def test_service_health_exposes_typed_state_and_reason(tmp_path):
    """快照字段含类型化 state/reason（issue #322），与迁移日志口径一致。"""
    config = AppConfig(_env_file=None, log_dir=str(tmp_path / "logs"))
    monitor = _monitor(_Probes(robot_ok=False), config=config)

    snapshot = await monitor.refresh(decisive=True)

    robot = snapshot.items[0]
    assert robot.state == "unavailable"
    assert robot.reason == robot.message
    healthy = snapshot.items[1]
    assert healthy.state == "healthy"
    assert healthy.reason == healthy.message
