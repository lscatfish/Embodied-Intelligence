"""GuiServer：FastAPI + Socket.IO 后端。"""

from __future__ import annotations

import asyncio
import time

import httpx
import socketio

from embodied_agent.agent.state import AgentState
from embodied_agent.config import AppConfig
from embodied_agent.gui.log_reader import normalize_entry
from embodied_agent.gui.logger import AgentLogger
from embodied_agent.gui.ops.speech_service import LocalSpeechServiceManager
from embodied_agent.robot.waypoint import WaypointManager

# EAI_BOX 被动探活：盒子心跳 5s 一拍，>10s 无推送（容忍丢一拍）判失联
_EAI_BOX_STALE_S = 10.0
# 状态条看门狗：后台循环探活，HTTP 只读缓存（请求零延迟，探活与业务解耦）
_PROBE_INTERVAL_HEALTHY_S = 3.0  # 全部在线时的探活间隔
_PROBE_INTERVAL_DEGRADED_S = 6.0  # 有服务离线时的退避间隔（离线设备不反复探测）
_PROBE_FAIL_THRESHOLD = 2  # 连续失败 N 次才标离线（单次抖动不翻转显示）

# 状态条服务清单（name 即前端徽标文案，顺序即展示顺序）
_SERVICE_NAMES = ("机器人", "视觉", "语音", "EAI_BOX", "大模型")


class GuiServer:
    """Web GUI 服务端。FastAPI + Socket.IO。"""

    def __init__(self, config: AppConfig):
        self.config = config
        self.waypoints = WaypointManager(config.waypoint_file)
        self.logger = AgentLogger(config.log_dir, gui=self)
        self.speech_service = LocalSpeechServiceManager(config)
        self.sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins="*")
        self._orchestrator = None
        self._emit_tasks: set = set()
        # EAI_BOX 最近一次推送时间（monotonic）；None = 从未收到
        self._eai_box_last_seen: float | None = None
        # 状态条看门狗：缓存的状态 + 各项连续失败计数 + 后台循环任务
        self._status_items: list[dict] | None = None
        self._status_fail_counts: dict[str, int] = {}
        self._status_watchdog_task: asyncio.Task | None = None

    def set_orchestrator(self, orchestrator) -> None:
        """注入 AgentOrchestrator（避免循环依赖）。"""
        self._orchestrator = orchestrator

    # ─── Facade（routes 通过这些方法访问 orchestrator，不穿透私有字段） ───

    @property
    def agent_running(self) -> bool:
        return self._orchestrator is not None

    def get_state(self) -> str:
        if self._orchestrator:
            return self._orchestrator.state.value
        return "idle"

    async def apply_config(self, changed_keys: set[str]) -> list[str]:
        if not self._orchestrator:
            return []
        return await self._orchestrator.apply_config(changed_keys)

    async def robot_get_pose(self):
        return await self._orchestrator.ctx.robot.get_pose()

    async def robot_move_to(self, pose) -> None:
        await self._orchestrator.ctx.robot.move_to(pose)

    async def handle_text_command(self, text: str) -> None:
        await self._orchestrator.handle_text_command(text)

    async def handle_stop(self) -> None:
        await self._orchestrator.handle_stop()

    def get_context(self):
        """校准等多服务协作场景的上下文访问。"""
        if not self._orchestrator:
            return None
        return self._orchestrator.ctx

    def get_transform_offset(self) -> dict:
        return self._orchestrator.ctx.robot.transform_offset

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
        self._emit("state.update", {"state": state.value})

    def push_log(self, entry: dict) -> None:
        # Agent 条目（无 source 字段）归一化为统一格式；speech/eai_box 已统一，直接转发
        if "source" not in entry:
            entry = normalize_entry(entry, "agent")
        self._emit("log.entry", entry)

    def push_progress(self, step: int, total: int, info: str = "") -> None:
        self._emit("robot.progress", {"step": step, "total": total, "info": info})

    def push_image(self, path: str) -> None:
        self._emit("image.new", {"path": path})

    def push_waypoint_update(self, name: str, pose_dict: dict) -> None:
        self._emit("waypoint.update", {"name": name, "pose": pose_dict})

    # ─── Socket.IO 事件（前端 → 后端） ───

    def _register_events(self) -> None:
        @self.sio.event
        async def connect(sid, environ):
            await self.sio.emit(
                "state.update", {"state": self._orchestrator.state.value if self._orchestrator else "idle"}
            )

        @self.sio.event
        async def task_abort(sid):
            if self._orchestrator:
                await self._orchestrator.handle_stop()

        @self.sio.event
        async def precheck_run(sid):
            results = await self._run_precheck()
            await self.sio.emit("precheck.result", {"items": results})

    async def _run_precheck(self) -> list[dict]:
        """执行预检。每项都是真实探活（收发往返 / HTTP health），不是 socket 状态——
        socket 对象存在不代表对端服务活着（TCP 半开连接盲区）。
        三项并发执行：串行最坏要等满三项超时（用户感知"预检按钮卡死"）。"""
        items = []
        if self._orchestrator:
            ctx = self._orchestrator.ctx
            # 每路探活隔离：一路非预期异常只降级该项，不拖垮整个预检（与看门狗一致）
            robot_r, vision_r, speech_r = await asyncio.gather(
                ctx.robot.probe(),
                ctx.vision.probe(),
                self._speech_status(ctx),
                return_exceptions=True,
            )
            robot_ok = robot_r is True
            vision_ok = vision_r is True
            speech_ok, speech_msg = (
                speech_r if isinstance(speech_r, tuple) else (False, f"探活异常: {speech_r}")
            )
            # 机器人：GETPOSE 真实往返（只读；复用业务连接，离线时锁内惰性重连）
            if robot_ok:
                robot_msg = "已连接（GETPOSE 探活通过）"
            else:
                robot_msg = "未连接（PC 主动连机械臂，核对 robot_host:robot_port 与臂上 Lua 服务端脚本）"
            items.append({"name": "机器人", "ok": robot_ok, "msg": robot_msg})
            # 视觉：非法命令探活（协议 4.3 保证 ERROR 回执，无副作用）
            vision_msg = (
                "已连接（探活通过）"
                if vision_ok
                else "未连接（无法与 VisionMaster 通信，核对 vision_host:vision_port 与 VM 服务）"
            )
            items.append({"name": "视觉", "ok": vision_ok, "msg": vision_msg})
            items.append({"name": "语音", "ok": speech_ok, "msg": speech_msg})
        return items

    async def _check_speech_health(self) -> tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{self.config.speech_url}/health")
            if resp.status_code != 200:
                return False, f"HTTP {resp.status_code}"
            data = resp.json()
            if data.get("ready"):
                return True, "已就绪"
            missing = [k for k, v in data.get("checks", {}).items() if not v]
            return False, f"未就绪: {', '.join(missing)}" if missing else "未就绪"
        except httpx.ConnectError:
            return False, "未连接"
        except Exception as exc:  # noqa: BLE001
            return False, f"检查异常: {exc}"

    # ─── 服务状态条（App 头部常驻，5s 轮询；与预检是"常驻指示"与"手动深查"的关系） ───

    def note_eai_box_activity(self) -> None:
        """记录一次 EAI_BOX 推送（LogIngestServer 每条消息调用）——被动探活数据源。"""
        self._eai_box_last_seen = time.monotonic()
        self._status_fail_counts["EAI_BOX"] = 0
        # 推送即存活证据：显示中的离线状态立即翻绿，不等下一轮探活
        if self._status_items:
            for item in self._status_items:
                if item["name"] == "EAI_BOX" and not item["ok"]:
                    item["ok"] = True
                    item["msg"] = "心跳恢复"

    async def get_service_status(self) -> list[dict]:
        """五项服务状态（读缓存）。后台看门狗按节奏探活；首次调用同步探一次。"""
        self._ensure_status_watchdog()
        if self._status_items is None:
            try:
                await self._probe_services_once()
            except Exception as exc:  # noqa: BLE001 - 首次探活失败不抛 500，返回空列表
                self.logger.log("gui", "status_probe_error", f"首次状态探活异常: {exc}", level="warning")
        return self._status_items or []

    def _ensure_status_watchdog(self) -> None:
        """惰性启动后台探活循环（任务必须持引用，防 GC 提前回收）。"""
        if self._status_watchdog_task is not None and not self._status_watchdog_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # 无事件循环（测试直接调用）：只靠首次同步探活
        self._status_watchdog_task = loop.create_task(self._status_watchdog_loop())

    async def _status_watchdog_loop(self) -> None:
        while True:
            healthy = bool(self._status_items) and all(i["ok"] for i in self._status_items)
            await asyncio.sleep(_PROBE_INTERVAL_HEALTHY_S if healthy else _PROBE_INTERVAL_DEGRADED_S)
            try:
                await self._probe_services_once()
            except Exception as exc:  # noqa: BLE001 - 看门狗单轮失败不影响下轮
                self.logger.log("gui", "status_probe_error", f"状态探活异常: {exc}", level="warning")

    async def _probe_services_once(self) -> None:
        """探活一轮并合并防抖：连续失败 ≥2 次才标离线；一次成功立即恢复在线。"""
        raw = await self._collect_service_status()
        previous = {i["name"]: i["ok"] for i in (self._status_items or [])}
        items = []
        for item in raw:
            name = item["name"]
            if item["ok"]:
                self._status_fail_counts[name] = 0
            else:
                self._status_fail_counts[name] = self._status_fail_counts.get(name, 0) + 1
                # 之前在线且未达阈值：保持在线显示（单次抖动不翻转）
                if previous.get(name, False) and self._status_fail_counts[name] < _PROBE_FAIL_THRESHOLD:
                    item = {**item, "ok": True, "msg": f"{item['msg']}（抖动，复核中）"}
            items.append(item)
        self._status_items = items

    async def _collect_service_status(self) -> list[dict]:
        if not self._orchestrator:
            return [{"name": n, "ok": False, "msg": "Agent 未启动"} for n in _SERVICE_NAMES]
        ctx = self._orchestrator.ctx
        # 每路探活隔离：return_exceptions=True，一路抛异常只降级该项，不丢整轮
        # （旧实现裸 gather 一路异常整轮作废 → 缓存定格、徽标永不更新的根因）
        robot_r, vision_r, speech_r, ai_r = await asyncio.gather(
            ctx.robot.probe(),
            ctx.vision.probe(),
            self._speech_status(ctx),
            ctx.ai.probe(),
            return_exceptions=True,
        )
        robot_ok = robot_r is True
        vision_ok = vision_r is True
        speech_ok, speech_msg = (
            speech_r if isinstance(speech_r, tuple) else (False, f"探活异常: {speech_r}")
        )
        ai_ok = ai_r is True

        def _probe_msg(ok: bool, result) -> str:
            if ok:
                return "探活通过"
            return f"无响应（{result}）" if isinstance(result, BaseException) else "无响应"

        return [
            {"name": "机器人", "ok": robot_ok, "msg": _probe_msg(robot_ok, robot_r)},
            {"name": "视觉", "ok": vision_ok, "msg": _probe_msg(vision_ok, vision_r)},
            {"name": "语音", "ok": speech_ok, "msg": speech_msg},
            self._eai_box_status(),
            {"name": "大模型", "ok": ai_ok, "msg": "已连接" if ai_ok else f"不可达（{ctx.config.ai_base_url}）"},
        ]

    async def _speech_status(self, ctx) -> tuple[bool, str]:
        if ctx.speech.is_connected:
            return True, "已连接"
        return await self._check_speech_health()

    def _eai_box_status(self) -> dict:
        """盒子被动探活：以最近推送时间判定，不做任何盒子侧主动调用。"""
        if self._eai_box_last_seen is None:
            return {"name": "EAI_BOX", "ok": False, "msg": "尚未收到盒子推送"}
        ago = time.monotonic() - self._eai_box_last_seen
        if ago <= _EAI_BOX_STALE_S:
            return {"name": "EAI_BOX", "ok": True, "msg": f"心跳 {ago:.0f}s 前"}
        return {"name": "EAI_BOX", "ok": False, "msg": f"超过 {_EAI_BOX_STALE_S:.0f}s 未收到盒子推送"}
