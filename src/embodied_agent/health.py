# SPDX-License-Identifier: Apache-2.0
"""统一运行时健康监控：探活结果类型、快照与兼容视图。

探活注册表化（issue #814）：monitor 按 `SERVICE_ORDER` 遍历组合根注入的描述符表
`probes`，每项服务一个 `ProbeDescriptor`（evidence_source + 探活 callable），不再
逐服务列参数、不再有 per-service 分支；新增服务 = `SERVICE_ORDER` 一行 + 组合根登记
一个描述符。speech 的两段式探活（WS 捷径 + HTTP 兜底）整体在 `speech/health_probe.py`
适配器中，本模块零领域层 import。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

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
class ProbeDescriptor:
    """探活描述符：一项服务 = evidence_source + 探活 callable（新增服务 = 登记一行）。

    `probe` 为 async callable：active_probe 型返回 bool（monitor 按 `ok_message` /
    `fail_message` 组装消息）；自持消息型（如 speech 适配器）返回 `(ok, message)`
    元组。`close` 为可选资源收尾钩子（如 speech 适配器释放 httpx client）。
    """

    evidence_source: EvidenceSource
    probe: Callable[[], Awaitable[bool | tuple[bool, str]]]
    ok_message: str = ""
    fail_message: str = ""
    close: Callable[[], Awaitable[None]] | None = None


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

    探活入口经描述符表显式注入（issue #398/#814）：robot/vision/ai/speech 四项描述符
    由组合根（gui/server.py）给全；本类不依赖 AgentContext，也不 import 任何领域服务
    层——按 `SERVICE_ORDER` 遍历描述符执行探活，消息文案随描述符走。
    """

    def __init__(
        self,
        *,
        probes: Mapping[ServiceId, ProbeDescriptor],
        logger=None,
        on_change: Callable[[HealthSnapshot], None] | None = None,
        healthy_interval_s: float = 3.0,
        degraded_interval_s: float = 6.0,
    ) -> None:
        self._probes = dict(probes)
        missing = [sid for sid in SERVICE_ORDER if sid != "eai_box" and sid not in self._probes]
        if missing:
            raise ValueError(f"探活描述符缺失（组合根须给全，eai_box 走被动心跳）: {missing}")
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

    def snapshot(self) -> HealthSnapshot:
        return self._snapshot

    async def start(self) -> None:
        """幂等启动后台看门狗。"""
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        self._closed = False
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())

    async def close(self) -> None:
        """停止看门狗并取消正在进行的探活；连带释放各描述符声明的资源。"""
        self._closed = True
        tasks = [task for task in (self._watchdog_task, self._refresh_task) if task is not None and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._watchdog_task = None
        self._refresh_task = None
        for desc in self._probes.values():
            if desc.close is not None:
                await desc.close()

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

        # 探活按 SERVICE_ORDER 遍历注入的描述符表（eai_box 走被动心跳，无描述符）
        active_ids = [sid for sid in SERVICE_ORDER if sid in self._probes]
        timed_results = await asyncio.gather(*(_timed(self._probes[sid].probe) for sid in active_ids))
        measured = dict(zip(active_ids, timed_results))

        heartbeat_age = None if self._eai_box_last_seen is None else time.monotonic() - self._eai_box_last_seen

        def _active(sid: ServiceId, desc: ProbeDescriptor, result: object, latency_ms: float) -> ServiceHealth:
            if isinstance(result, tuple):
                # 自持消息型（speech 适配器）：结果即 (ok, message)
                ok, message = bool(result[0]), str(result[1])
            elif isinstance(result, BaseException):
                # active_probe 型异常报"无响应"（原 _active 口径）；connection 型报"探活异常"
                ok = False
                message = f"无响应（{result}）" if desc.evidence_source == "active_probe" else f"探活异常: {result}"
            elif result is True:
                ok = True
                message = desc.ok_message
            else:
                ok = False
                message = desc.fail_message
            return ServiceHealth(
                sid,
                SERVICE_LABELS[sid],
                ok,
                message,
                checked_at,
                latency_ms,
                desc.evidence_source,
                checked_at if ok else None,
                0 if ok else 1,
            )

        raw_items: list[ServiceHealth] = []
        for sid in SERVICE_ORDER:
            if sid == "eai_box":
                raw_items.append(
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
                    )
                )
                continue
            result, latency_ms = measured[sid]
            raw_items.append(_active(sid, self._probes[sid], result, latency_ms))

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
