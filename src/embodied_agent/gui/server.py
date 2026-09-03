# SPDX-License-Identifier: Apache-2.0
"""GuiServer：FastAPI + Socket.IO 后端。"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import socketio

from embodied_agent.agent.observation import ObservationSiteStore
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.logs.logger import AgentLogger
from embodied_agent.gui.logs.reader import normalize_entry
from embodied_agent.gui.logs.visibility import VisibilityPolicy
from embodied_agent.gui.ops.speech.service import LocalSpeechServiceManager
from embodied_agent.gui.task_image_presentation import TaskImagePresentationService
from embodied_agent.health import (
    SERVICE_LABELS,
    SERVICE_ORDER,
    HealthSnapshot,
    ProbeDescriptor,
    ServiceId,
    SystemHealthMonitor,
)
from embodied_agent.robot.motion_hub import MotionControlHub
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.speech.client.health_probe import make_speech_probe

if TYPE_CHECKING:
    from embodied_agent.agent.tasks.task_activity import TaskActivity

# 状态条服务清单（name 即前端徽标文案，顺序即展示顺序）：唯一来源是 health 注册表
_SERVICE_NAMES = tuple(SERVICE_LABELS[service_id] for service_id in SERVICE_ORDER)


class GuiServer:
    """Web GUI 服务端。FastAPI + Socket.IO。"""

    def __init__(self, config: AppConfig, emit=None):
        self.config = config
        self.waypoints = WaypointManager(config.waypoint_file)
        # 站点管理 API 消费 v2 观察点配置（issue #1333 grilling 1/7：sites.py 唯一真实实现）；
        # self.stations 是旧 v1 站位链（StationProvider 注入系）的过渡保留，W3b 随旧实现退役
        self.sites = ObservationSiteStore(config.observation_sites_file)
        self.stations = ObservationStationStore(config.observation_stations_file)
        self.logger = AgentLogger(config.log_dir, gui=self)
        self._visibility = VisibilityPolicy()
        self.speech_service = LocalSpeechServiceManager(config)
        self.sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins="*")
        # 推送出口注入 seam（issue #788）：缺省 = 内部 _emit（sio 调度），显式传入
        # （如测试 recording emit）时全局替换；TaskImagePresentationService 同源接线。
        self._emit_sink = emit if emit is not None else self._emit
        self.task_images = TaskImagePresentationService(self._emit_sink)
        self._orchestrator = None
        self._placement_correction = None
        self._config_committer = None
        # 统一运动控制 hub（issue #667 期 4，4c 终态）：运动下发权唯一裁决者，
        # 模块激活注册表 + 僵持/断线自动释放（liveness 回调与 debug 心跳租约）。
        self.motion_hub = MotionControlHub()
        self._emit_tasks: set = set()
        # 变化推送门控：真实状态由 SystemHealthMonitor 单一拥有，此处不缓存状态条
        # （issue #788：service_status_items() 直接读 monitor 快照）。
        self._last_health_oks: dict[str, bool] | None = None
        self._health_monitor: SystemHealthMonitor | None = None
        # 健康探活覆写 seam（issue #788）：None = 未覆写，set_orchestrator 用 ctx 适配兜底；
        # 探活委托经本表迟绑定求值，热替换对后续探活生效（issue #398 语义不变）。
        self._health_probe_overrides: dict[str, Callable] = {}

    def set_orchestrator(self, orchestrator) -> None:
        """注入 AgentOrchestrator（避免循环依赖）。"""
        self._orchestrator = orchestrator
        # 健康探活显式注入（issue #398/#814）：SystemHealthMonitor 不收 AgentContext，
        # 组合根此处从 ctx 适配出探活描述符表（每项服务一个 ProbeDescriptor，新增服务
        # = SERVICE_ORDER 一行 + 此处登记一个描述符）；探活经 _health_probe_overrides
        # 迟绑定求值——未覆写项保持原 `ctx.robot.probe` 调用点求值语义（服务对象热替换
        # 对后续探活生效），set_health_probes 显式覆写时立即接管。
        ctx = orchestrator.ctx
        self._health_monitor = SystemHealthMonitor(
            probes=self._build_health_probes(ctx),
            logger=self.logger,
            on_change=self._on_health_snapshot,
        )

    def _build_health_probes(self, ctx) -> dict[ServiceId, ProbeDescriptor]:
        """组合根装配五项探活描述符表（issue #814）：active_probe 型消息文案随描述符走。

        speech 用 `make_speech_probe` 适配器——WS 已连接捷径 + HTTP `/health` 兜底
        两段式语义整体在 speech 模块（issue #410/#814），httpx client 生命周期随适配器，
        经 `close=` 钩子由 monitor.close() 连带释放。ai 消息与 speech url 走 callable
        每次探活现读：config_committer 对 `ai_base_url` / `speech_url` 运行时热应用后
        下一次探活即反映（与旧实现每次刷新现读 config 行为等价，issue #814）。
        """
        speech_probe = make_speech_probe(
            lambda: self._override_speech_connected(ctx.speech.is_connected),
            url=lambda: self.config.speech_url,
        )

        async def _ai_status() -> tuple[bool, str]:
            ok = await self._override_probe("ai", ctx.ai.probe)()
            return ok, ("已连接" if ok else f"不可达（{self.config.ai_base_url}）")

        return {
            "robot": ProbeDescriptor(
                "active_probe",
                lambda: self._override_probe("robot", ctx.robot.probe)(),
                ok_message="已连接（GETPOSE 探活通过）",
                fail_message="未连接（PC 主动连机械臂，核对 robot_host:robot_port 与臂上 Lua 服务端脚本）",
            ),
            "vision": ProbeDescriptor(
                "active_probe",
                lambda: self._override_probe("vision", ctx.vision.probe)(),
                ok_message="已连接（探活通过）",
                fail_message=(
                    "未连接（检查 MVS SDK、相机选择器与 GigE 网卡；具体失败原因见日志 mvs_probe_failed）"
                    if self.config.vision_capture_backend == "mvs"
                    else "未连接（无法与 VisionMaster 通信，核对 vision_host:vision_port 与 VM 服务）"
                ),
            ),
            "ai": ProbeDescriptor("active_probe", _ai_status),
            "speech": ProbeDescriptor("connection", speech_probe, close=speech_probe.close),
        }

    def set_health_probes(
        self,
        *,
        robot_probe: Callable[[], Awaitable[bool]] | None = None,
        vision_probe: Callable[[], Awaitable[bool]] | None = None,
        ai_probe: Callable[[], Awaitable[bool]] | None = None,
        speech_connected: Callable[[], bool] | None = None,
    ) -> None:
        """覆写健康探活 callable（issue #788 seam）：显式传入的项覆盖默认，未传的项保持现状。

        探活委托迟绑定：热替换对后续探活立即生效（issue #398 语义不变）；
        组合根（cli.py）不调用本方法，维持 set_orchestrator 的 ctx 适配默认。
        """
        if robot_probe is not None:
            self._health_probe_overrides["robot"] = robot_probe
        if vision_probe is not None:
            self._health_probe_overrides["vision"] = vision_probe
        if ai_probe is not None:
            self._health_probe_overrides["ai"] = ai_probe
        if speech_connected is not None:
            self._health_probe_overrides["speech"] = speech_connected

    def _override_probe(self, key: str, default: Callable) -> Callable:
        override = self._health_probe_overrides.get(key)
        return override if override is not None else default

    def _override_speech_connected(self, default: bool) -> bool:
        override = self._health_probe_overrides.get("speech")
        return override() if override is not None else default

    def _on_health_snapshot(self, snapshot: HealthSnapshot) -> None:
        """把类型化健康快照投影成现有 REST 结构；仅在状态变化时推送增量事件。

        状态条读取不再走本回调缓存——monitor 是单一事实源，REST/测试经
        service_status_items() 直接读 monitor 快照（issue #788）；Socket.IO 只在
        任一服务 ok 翻转时推送（首轮建立基线不推送，issue #322 变化推送）。
        """
        oks = {item.service_id: item.ok for item in snapshot.items}
        changed = self._last_health_oks is not None and oks != self._last_health_oks
        self._last_health_oks = oks
        if changed:
            self._emit_sink("health.snapshot", {"items": snapshot.legacy_items()})

    async def start_health_monitor(self) -> None:
        """组合根启动健康看门狗：生命周期归启动/关停，不再由首个 GUI 请求惰性启动。"""
        if self._health_monitor is not None:
            await self._health_monitor.start()

    def set_placement_correction(self, service) -> None:
        """注入后端持有的放置校正会话，用于全局前端连接生命周期。"""
        self._placement_correction = service

    def set_config_committer(self, committer) -> None:
        """注入配置事务管家（issue #309）：所有配置写入口的唯一提交 seam。"""
        self._config_committer = committer

    async def commit_config(self, patch):
        """提交配置 patch：验证 → diff → 热应用 → 全成才落盘 + 换内存。"""
        if self._config_committer is None:
            raise RuntimeError("配置管家未接线（组合根未注入 ConfigCommitter）")
        return await self._config_committer.commit(patch)

    # ─── Facade（routes 通过这些方法访问 orchestrator，不穿透私有字段） ───

    @property
    def agent_running(self) -> bool:
        return self._orchestrator is not None

    def get_state(self) -> str:
        if self._orchestrator:
            return self._orchestrator.state.value
        return "idle"

    async def robot_get_pose(self):
        return await self._orchestrator.ctx.robot.get_pose()

    async def robot_goto_waypoint(self, name: str) -> None:
        """移动到命名点位（查表 + #1027 未示教守卫，统一命名点位移动挡位）。

        waypoints/zones goto 与 debug/arm/goto 收敛到同一服务端路径（issue #1293）。
        """
        await (await self._orchestrator.ctx.motion.manual()).goto_named(name)

    async def handle_text_command(self, text: str) -> None:
        await self._orchestrator.handle_text_command(text)

    async def handle_stop(self) -> None:
        await self._orchestrator.handle_stop()

    def get_context(self):
        """校准等多服务协作场景的上下文访问。"""
        if not self._orchestrator:
            return None
        return self._orchestrator.ctx

    # ─── 推送（Agent 调用，均为同步，内部调度 emit） ───

    def _emit(self, event: str, data: dict) -> None:
        """在运行中的事件循环里调度 Socket.IO 推送；无循环时静默跳过。"""
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.sio.emit(event, data))
        self._emit_tasks.add(task)
        task.add_done_callback(self._on_emit_done)

    def _on_emit_done(self, task) -> None:
        """回收 emit 任务，吞掉发送失败（客户端断开属正常）。"""
        self._emit_tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def push_state(self, state: AgentState) -> None:
        self.task_images.observe_state(state.value)
        self._emit_sink("state.update", {"state": state.value})

    def push_log(self, entry: dict) -> None:
        self.task_images.observe_log(entry)
        # Agent 条目（无 source 字段）归一化为统一格式；speech/eai_box 已统一，直接转发
        if "source" not in entry:
            entry = normalize_entry(entry, "agent")
        # 可见性策略：debug 隐藏 + info 节流；不可见仅落盘（落盘由各源上游负责）
        if self._visibility.visible(entry):
            self._emit_sink("log.entry", entry)

    def push_activity(self, activity: TaskActivity) -> None:
        """TaskActivity 结构化事件（issue #393）：只交展示层投影，不新增 Socket 事件——
        task_image.snapshot/upsert/activity 三事件载荷形状不变，前端零改动。"""
        self.task_images.observe_task_activity(activity.payload())

    def begin_task_image_session(self, task_kind: str) -> None:
        self.task_images.begin_session(task_kind)

    # ─── Socket.IO 事件（前端 → 后端） ───

    def _register_events(self) -> None:
        @self.sio.event
        async def connect(sid, environ):
            if self._placement_correction is not None:
                self._placement_correction.client_connected(sid)
            await self.sio.emit(
                "state.update", {"state": self._orchestrator.state.value if self._orchestrator else "idle"}
            )
            await self.sio.emit("task_image.snapshot", self.task_images.snapshot(), to=sid)
            if self._health_monitor is not None:
                await self.sio.emit(
                    "health.snapshot",
                    {"items": self._health_monitor.snapshot().legacy_items()},
                    to=sid,
                )

        @self.sio.event
        async def disconnect(sid):
            if self._placement_correction is not None:
                self._placement_correction.client_disconnected(sid)

        @self.sio.event
        async def task_abort(sid):
            if self._orchestrator:
                await self._orchestrator.handle_stop()

    async def run_precheck(self) -> list[dict]:
        """手动预检：无防抖刷新统一健康监控，并写回状态条同一份快照。"""
        if self._health_monitor is None:
            return [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
        await self._health_monitor.refresh(decisive=True)
        return self.service_status_items()

    # ─── 服务状态条（App 头部常驻，5s 轮询；与预检是"常驻指示"与"手动深查"的关系） ───

    def note_eai_box_activity(self) -> None:
        """记录一次 EAI_BOX 推送（LogIngestServer 每条消息调用）——被动探活数据源。

        心跳时间戳由 SystemHealthMonitor 单一拥有；监控器未接线（orchestrator 未注入）
        时推送证据丢弃，与「Agent 未启动」口径一致。
        """
        self.record_eai_box_heartbeat(seen_at=time.monotonic())

    def record_eai_box_heartbeat(self, seen_at: float | None = None) -> None:
        """记录一次 EAI_BOX 被动心跳（issue #788 公开 seam）；未接线时丢弃。"""
        if self._health_monitor is not None:
            self._health_monitor.record_heartbeat("eai_box", seen_at=seen_at)

    def service_status_items(self) -> list[dict]:
        """五项服务状态只读快照（monitor 单一事实源）；未接线时全离线兜底。"""
        if self._health_monitor is None:
            return [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
        return self._health_monitor.snapshot().legacy_items()

    async def get_service_status(self) -> list[dict]:
        """五项服务状态（读统一快照，monitor 单一事实源）；看门狗生命周期归组合根，此处幂等兜底。"""
        if self._health_monitor is None:
            return [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
        await self._health_monitor.start()
        if not self._health_monitor.snapshot().items:
            try:
                await self.probe_services_once()
            except Exception as exc:  # noqa: BLE001 - 首次探活失败不抛 500
                self.logger.log("health", "probe_error", f"首次状态探活异常: {exc}", level="warning")
        return self.service_status_items()

    async def probe_services_once(self) -> None:
        """委托统一健康监控执行一轮防抖探活（公开运维方法，issue #788）。"""
        if self._health_monitor is None:
            return
        await self._health_monitor.refresh()

    async def close_health_monitor(self) -> None:
        """关闭统一健康监控及其复用资源。"""
        if self._health_monitor is not None:
            await self._health_monitor.close()
