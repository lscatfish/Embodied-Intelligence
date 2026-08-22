"""GuiServer：FastAPI + Socket.IO 后端。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import socketio

from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.log_reader import normalize_entry
from embodied_agent.gui.log_visibility import VisibilityPolicy
from embodied_agent.gui.logger import AgentLogger
from embodied_agent.gui.ops.speech_service import LocalSpeechServiceManager
from embodied_agent.gui.task_image_presentation import TaskImagePresentationService
from embodied_agent.health import SERVICE_LABELS, SERVICE_ORDER, HealthSnapshot, SystemHealthMonitor
from embodied_agent.robot.motion_hub import MotionControlHub
from embodied_agent.robot.waypoint import WaypointManager

if TYPE_CHECKING:
    from embodied_agent.agent.tasks.task_activity import TaskActivity

# 状态条服务清单（name 即前端徽标文案，顺序即展示顺序）：唯一来源是 health 注册表
_SERVICE_NAMES = tuple(SERVICE_LABELS[service_id] for service_id in SERVICE_ORDER)


class GuiServer:
    """Web GUI 服务端。FastAPI + Socket.IO。"""

    def __init__(self, config: AppConfig):
        self.config = config
        self.waypoints = WaypointManager(config.waypoint_file)
        self.stations = ObservationStationStore(config.observation_stations_file)
        self.logger = AgentLogger(config.log_dir, gui=self)
        self._visibility = VisibilityPolicy()
        self.speech_service = LocalSpeechServiceManager(config)
        self.sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins="*")
        self.task_images = TaskImagePresentationService(self._emit)
        self._orchestrator = None
        self._placement_correction = None
        self._config_committer = None
        # 统一运动控制 hub（issue #667 期 4a，共存方式 A）：顶替 RobotOperationGate 单例，
        # 兼容面（acquire/release/busy_for/owner）保持 7 个会话调用点零改动；
        # motion_hub 为新端点语义名，与 robot_operation_gate 指向同一实例。
        # 旧属性名保留至 4c 期随 gate 类删除一并退役（届时全仓扫残留）。
        self.robot_operation_gate = MotionControlHub()
        self.motion_hub = self.robot_operation_gate
        self._emit_tasks: set = set()
        # 缓存投影与变化推送门控：真实状态由 SystemHealthMonitor 单一拥有。
        self._status_items: list[dict] | None = None
        self._last_health_oks: dict[str, bool] | None = None
        self._health_monitor: SystemHealthMonitor | None = None

    def set_orchestrator(self, orchestrator) -> None:
        """注入 AgentOrchestrator（避免循环依赖）。"""
        self._orchestrator = orchestrator
        # 健康探活显式注入（issue #398）：SystemHealthMonitor 不依赖 AgentContext，
        # 此处从 ctx 适配出探活 callable；lambda 迟绑定保持与原 `ctx.robot.probe`
        # 调用点求值一致的语义（服务对象热替换对后续探活生效）
        ctx = orchestrator.ctx
        self._health_monitor = SystemHealthMonitor(
            robot_probe=lambda: ctx.robot.probe(),
            vision_probe=lambda: ctx.vision.probe(),
            ai_probe=lambda: ctx.ai.probe(),
            speech_connected=lambda: ctx.speech.is_connected,
            config=self.config,
            logger=self.logger,
            on_change=self._on_health_snapshot,
        )

    def _on_health_snapshot(self, snapshot: HealthSnapshot) -> None:
        """把类型化健康快照投影成现有 REST 结构；仅在状态变化时推送增量事件。

        缓存每轮刷新（REST/测试读取），Socket.IO 只在任一服务 ok 翻转时推送——
        首轮建立基线不推送，客户端首帧由连接事件与 REST 兜底（issue #322 变化推送）。
        """
        self._status_items = snapshot.legacy_items()
        oks = {item.service_id: item.ok for item in snapshot.items}
        changed = self._last_health_oks is not None and oks != self._last_health_oks
        self._last_health_oks = oks
        if changed:
            self._emit("health.snapshot", {"items": self._status_items})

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

    async def robot_move_to(self, pose) -> None:
        await (await self._orchestrator.ctx.motion.manual()).move_joint(pose)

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
        self._emit("state.update", {"state": state.value})

    def push_log(self, entry: dict) -> None:
        self.task_images.observe_log(entry)
        # Agent 条目（无 source 字段）归一化为统一格式；speech/eai_box 已统一，直接转发
        if "source" not in entry:
            entry = normalize_entry(entry, "agent")
        # 可见性策略：debug 隐藏 + info 节流；不可见仅落盘（落盘由各源上游负责）
        if self._visibility.visible(entry):
            self._emit("log.entry", entry)

    def push_activity(self, activity: TaskActivity) -> None:
        """TaskActivity 结构化事件（issue #393）：只交展示层投影，不新增 Socket 事件——
        task_image.snapshot/upsert/activity 三事件载荷形状不变，前端零改动。"""
        self.task_images.observe_task_activity(activity.payload())

    def push_image(self, path: str) -> None:
        self._emit("image.new", {"path": path})

    def begin_task_image_session(self, task_kind: str) -> None:
        self.task_images.begin_session(task_kind)

    def push_waypoint_update(self, name: str, pose_dict: dict) -> None:
        self._emit("waypoint.update", {"name": name, "pose": pose_dict})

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

        @self.sio.event
        async def precheck_run(sid):
            results = await self._run_precheck()
            await self.sio.emit("precheck.result", {"items": results})

    async def _run_precheck(self) -> list[dict]:
        """手动预检：无防抖刷新统一健康监控，并写回状态条同一份快照。"""
        if self._health_monitor is None:
            return [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
        snapshot = await self._health_monitor.refresh(decisive=True)
        self._status_items = snapshot.legacy_items()
        return self._status_items

    # ─── 服务状态条（App 头部常驻，5s 轮询；与预检是"常驻指示"与"手动深查"的关系） ───

    def note_eai_box_activity(self) -> None:
        """记录一次 EAI_BOX 推送（LogIngestServer 每条消息调用）——被动探活数据源。

        心跳时间戳由 SystemHealthMonitor 单一拥有；监控器未接线（orchestrator 未注入）
        时推送证据丢弃，与「Agent 未启动」口径一致。
        """
        if self._health_monitor is not None:
            self._health_monitor.record_heartbeat("eai_box", seen_at=time.monotonic())

    async def get_service_status(self) -> list[dict]:
        """五项服务状态（读统一缓存）；看门狗生命周期归组合根，此处幂等兜底。"""
        if self._health_monitor is None:
            return [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
        await self._health_monitor.start()
        if not self._health_monitor.snapshot().items:
            try:
                await self._probe_services_once()
            except Exception as exc:  # noqa: BLE001 - 首次探活失败不抛 500
                self.logger.log("health", "probe_error", f"首次状态探活异常: {exc}", level="warning")
        return self._health_monitor.snapshot().legacy_items()

    async def _probe_services_once(self) -> None:
        """兼容既有测试/内部调用：委托统一健康监控执行一轮防抖探活。"""
        if self._health_monitor is None:
            self._status_items = [{"name": name, "ok": False, "msg": "Agent 未启动"} for name in _SERVICE_NAMES]
            return
        snapshot = await self._health_monitor.refresh()
        self._status_items = snapshot.legacy_items()

    async def close_health_monitor(self) -> None:
        """关闭统一健康监控及其复用资源。"""
        if self._health_monitor is not None:
            await self._health_monitor.close()
