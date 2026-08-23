"""统一运行时健康监控：探活结果类型、快照与兼容视图。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Literal

import httpx

from embodied_agent.config import AppConfig
from embodied_agent.net.http import new_client
from embodied_agent.speech.health_probe import WORDING_HEALTH_MONITOR, probe_speech_health_sync

ServiceId = Literal["robot", "vision", "speech", "eai_box", "ai"]
EvidenceSource = Literal["active_probe", "connection", "heartbeat"]

# 五项服务的唯一注册表：稳定 ID + 展示名 + 顺序。状态条、关停日志与健康探活共用，
# 新增服务只改这里（issue #322 服务名单单点）。
SERVICE_ORDER: tuple[ServiceId, ...] = ("robot", "vision", "speech", "eai_box", "ai")
SERVICE_LABELS: dict[ServiceId, str] = {
    "robot": "机器人",
    "vision": "视觉",
    "speech": "语音",
    "eai_box": "EAI_BOX",
    "ai": "大模型",
}


@dataclass(frozen=True)
class ServiceHealth:
    """单项服务健康状态；服务 ID 稳定，展示名称只用于兼容现有 REST。"""

    service_id: ServiceId
    name: str
    ok: bool
    message: str
    checked_at: str
    latency_ms: float
    evidence_source: EvidenceSource
    last_healthy_at: str | None = None
    consecutive_failures: int = 0

    @property
    def state(self) -> Literal["healthy", "unavailable"]:
        """类型化状态（issue #322 字段）：与迁移日志的 from/to 同口径。"""
        return "healthy" if self.ok else "unavailable"

    @property
    def reason(self) -> str:
        """类型化原因（issue #322 字段）：当前状态的中文说明。"""
        return self.message

    def legacy_item(self) -> dict:
        """返回现有 `/api/service_status` 与预检使用的兼容结构。"""
        return {"name": self.name, "ok": self.ok, "msg": self.message}


@dataclass(frozen=True)
class HealthSnapshot:
    """一次不可变健康快照。"""

    items: tuple[ServiceHealth, ...] = ()

    def legacy_items(self) -> list[dict]:
        return [item.legacy_item() for item in self.items]


class SystemHealthMonitor:
    """集中执行五项健康检查并发布类型化快照。

    探活入口显式注入（issue #398）：robot/vision/ai 各收一个无参 async 探活
    callable（返回 True = 健康），speech 收一个同步连接判断 callable；
    本类不依赖 AgentContext，组合根（gui/server.py）负责从 ctx 适配。
    """

    def __init__(
        self,
        *,
        robot_probe: Callable[[], Awaitable[bool]],
        vision_probe: Callable[[], Awaitable[bool]],
        ai_probe: Callable[[], Awaitable[bool]],
        speech_connected: Callable[[], bool],
        config: AppConfig,
        logger=None,
        on_change: Callable[[HealthSnapshot], None] | None = None,
        healthy_interval_s: float = 3.0,
        degraded_interval_s: float = 6.0,
        health_client: httpx.Client | None = None,
    ) -> None:
        self._robot_probe = robot_probe
        self._vision_probe = vision_probe
        self._ai_probe = ai_probe
        self._speech_connected = speech_connected
        self._config = config
        self._logger = logger
        self._on_change = on_change
        self._snapshot = HealthSnapshot()
        self._eai_box_last_seen: float | None = None
        self._fail_threshold = 2
        self._refresh_task: asyncio.Task[HealthSnapshot] | None = None
        # 在飞刷新轮的防抖语义：decisive（手动预检）与非 decisive（看门狗）不共享同一轮
        self._refresh_decisive = False
        self._watchdog_task: asyncio.Task | None = None
        self._healthy_interval_s = healthy_interval_s
        self._degraded_interval_s = degraded_interval_s
        self._closed = False
        # 注入的 health client 优先；None 时在首次语音 HTTP 检查时惰性 new_client()（:184 语义保留）
        self._health_client: httpx.Client | None = health_client

    def snapshot(self) -> HealthSnapshot:
        return self._snapshot

    async def start(self) -> None:
        """幂等启动后台看门狗。"""
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        self._closed = False
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())

    async def close(self) -> None:
        """停止看门狗并取消正在进行的探活。"""
        self._closed = True
        tasks = [task for task in (self._watchdog_task, self._refresh_task) if task is not None and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._watchdog_task = None
        self._refresh_task = None
        if self._health_client is not None:
            client, self._health_client = self._health_client, None
            await asyncio.to_thread(client.close)

    async def _watchdog_loop(self) -> None:
        while not self._closed:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单轮隔离，下一轮继续
                if self._logger is not None:
                    self._logger.log("health", "probe_error", f"健康探活异常: {exc}", level="warning")
            healthy = bool(self._snapshot.items) and all(item.ok for item in self._snapshot.items)
            await asyncio.sleep(self._healthy_interval_s if healthy else self._degraded_interval_s)

    def record_heartbeat(self, service_id: ServiceId, *, seen_at: float | None = None) -> None:
        """记录被动心跳；当前被动源只有 EAI_BOX。"""
        if service_id != "eai_box":
            raise ValueError(f"服务 {service_id} 不使用被动心跳")
        self._eai_box_last_seen = time.monotonic() if seen_at is None else seen_at
        if not self._snapshot.items:
            return
        eai_box = next(item for item in self._snapshot.items if item.service_id == "eai_box")
        if eai_box.ok:
            return
        checked_at = datetime.now().isoformat(timespec="milliseconds")
        items = tuple(
            replace(
                item,
                ok=True,
                message="心跳恢复",
                checked_at=checked_at,
                latency_ms=0.0,
                last_healthy_at=checked_at,
                consecutive_failures=0,
            )
            if item.service_id == "eai_box" and not item.ok
            else item
            for item in self._snapshot.items
        )
        self._publish(HealthSnapshot(items))

    async def _speech_status(self) -> tuple[bool, str]:
        # WS 优先捷径（保留）：已连接就不发 HTTP，是优化不是分叉
        if self._speech_connected():
            return True, "已连接"

        def _sync_check() -> tuple[bool, str]:
            try:
                if self._health_client is None:
                    self._health_client = new_client()  # 共享 SSLContext，消除证书初始化暗账（issue #355）
                # 就绪判定唯一实现：speech/health_probe.py（issue #410）
                result = probe_speech_health_sync(
                    self._config.speech_url,
                    timeout=2.0,
                    wording=WORDING_HEALTH_MONITOR,
                    client=self._health_client,
                )
            except Exception as exc:  # noqa: BLE001 - 异常作为健康结果返回
                return False, f"检查异常: {exc}"
            return result.ready, result.msg

        return await asyncio.to_thread(_sync_check)

    async def refresh(self, *, decisive: bool = False) -> HealthSnapshot:
        """立即执行一轮检查；并发调用共享同一轮真实探活。

        共享仅限防抖语义相同的轮：手动预检（decisive，不走防抖）撞上在飞的看门狗轮
        （非 decisive）时，先等在飞轮结束再单独跑一轮——否则预检会拿到防抖结果。
        """
        task = self._refresh_task
        if task is not None and not task.done() and self._refresh_decisive != decisive:
            try:
                await asyncio.shield(task)
            except Exception:  # noqa: BLE001 - 在飞轮失败不阻断本轮；CancelledError 照常上浮
                pass
            task = None
        if task is None or task.done():
            task = asyncio.create_task(self._refresh_once(decisive=decisive))
            self._refresh_task = task
            self._refresh_decisive = decisive
        try:
            return await asyncio.shield(task)
        finally:
            if self._refresh_task is task and task.done():
                self._refresh_task = None

    async def _refresh_once(self, *, decisive: bool) -> HealthSnapshot:
        """立即执行一轮检查；decisive 保留给手动预检的无防抖语义。"""
        checked_at = datetime.now().isoformat(timespec="milliseconds")

        async def _timed(probe) -> tuple[object, float]:
            started = time.monotonic()
            try:
                result = await probe()
            except Exception as exc:  # 每路结果隔离，异常由状态承载；CancelledError 照常上浮
                result = exc
            return result, (time.monotonic() - started) * 1000

        robot_r, vision_r, speech_r, ai_r = await asyncio.gather(
            _timed(self._robot_probe),
            _timed(self._vision_probe),
            _timed(self._speech_status),
            _timed(self._ai_probe),
        )
        speech_result, speech_latency = speech_r
        if isinstance(speech_result, tuple):
            speech_ok, speech_message = speech_result
        else:
            speech_ok, speech_message = False, f"探活异常: {speech_result}"
        heartbeat_age = None if self._eai_box_last_seen is None else time.monotonic() - self._eai_box_last_seen

        def _active(
            service_id: ServiceId,
            name: str,
            measured: tuple[object, float],
            ok_message: str,
            fail_message: str,
        ) -> ServiceHealth:
            result, latency_ms = measured
            ok = result is True
            message = (
                ok_message if ok else (f"无响应（{result}）" if isinstance(result, BaseException) else fail_message)
            )
            return ServiceHealth(
                service_id,
                name,
                ok,
                message,
                checked_at,
                latency_ms,
                "active_probe",
                checked_at if ok else None,
                0 if ok else 1,
            )

        raw_items = (
            _active(
                "robot",
                SERVICE_LABELS["robot"],
                robot_r,
                "已连接（GETPOSE 探活通过）",
                "未连接（PC 主动连机械臂，核对 robot_host:robot_port 与臂上 Lua 服务端脚本）",
            ),
            _active(
                "vision",
                SERVICE_LABELS["vision"],
                vision_r,
                "已连接（探活通过）",
                "未连接（无法与 VisionMaster 通信，核对 vision_host:vision_port 与 VM 服务）",
            ),
            ServiceHealth(
                "speech",
                SERVICE_LABELS["speech"],
                speech_ok,
                speech_message,
                checked_at,
                speech_latency,
                "connection",
                checked_at if speech_ok else None,
                0 if speech_ok else 1,
            ),
            ServiceHealth(
                "eai_box",
                SERVICE_LABELS["eai_box"],
                heartbeat_age is not None and heartbeat_age <= 10.0,
                (
                    "尚未收到盒子推送"
                    if heartbeat_age is None
                    else f"心跳 {heartbeat_age:.0f}s 前"
                    if heartbeat_age <= 10.0
                    else "超过 10s 未收到盒子推送"
                ),
                checked_at,
                0.0,
                "heartbeat",
                checked_at if heartbeat_age is not None and heartbeat_age <= 10.0 else None,
                0 if heartbeat_age is not None and heartbeat_age <= 10.0 else 1,
            ),
            _active("ai", SERVICE_LABELS["ai"], ai_r, "已连接", f"不可达（{self._config.ai_base_url}）"),
        )
        previous = {item.service_id: item for item in self._snapshot.items}
        items: list[ServiceHealth] = []
        for raw in raw_items:
            old = previous.get(raw.service_id)
            if raw.ok:
                items.append(replace(raw, last_healthy_at=checked_at, consecutive_failures=0))
                continue

            failures = self._fail_threshold if decisive else (old.consecutive_failures if old else 0) + 1
            current = replace(
                raw,
                last_healthy_at=old.last_healthy_at if old else None,
                consecutive_failures=failures,
            )
            if old is not None and old.ok and failures < self._fail_threshold:
                current = replace(current, ok=True, message=f"{raw.message}（抖动，复核中）")
            items.append(current)

        self._publish(HealthSnapshot(tuple(items)), previous=previous)
        return self._snapshot

    def _publish(
        self,
        new_snapshot: HealthSnapshot,
        *,
        previous: dict[ServiceId, ServiceHealth] | None = None,
    ) -> None:
        previous = previous or {item.service_id: item for item in self._snapshot.items}
        if self._snapshot.items and self._logger is not None:
            for item in new_snapshot.items:
                old = previous[item.service_id]
                if old.ok == item.ok:
                    continue
                data = json.dumps(
                    {
                        "service_id": item.service_id,
                        "from": "healthy" if old.ok else "unavailable",
                        "to": "healthy" if item.ok else "unavailable",
                        "reason": item.message,
                        "latency_ms": round(item.latency_ms, 1),
                        "consecutive_failures": item.consecutive_failures,
                        "evidence_source": item.evidence_source,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                self._logger.log(
                    "health",
                    "transition",
                    data,
                    level="info" if item.ok else "warning",
                )
        self._snapshot = new_snapshot
        if self._on_change is not None:
            try:
                self._on_change(new_snapshot)
            except Exception as exc:  # noqa: BLE001 - 观察者失败不得破坏健康状态发布
                if self._logger is not None:
                    self._logger.log("health", "publish_error", f"健康快照推送失败: {exc}", level="warning")
