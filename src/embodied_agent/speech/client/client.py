# SPDX-License-Identifier: Apache-2.0
"""Agent 端语音交互客户端。连接 PC 语音服务的 /v1/events 和 /v1/tts。

支持断线自动重连（指数退避、无限重试）。

公开契约（issue #790 波 1）：只读观测 `base_url` / `ws` / `reconnect_pending` /
`is_connected`，事件读取 `listen(ws)`、分发 `dispatch_loop()`、连接状态
`set_connected()`、单次建连 `connect_once()`，TTS 观测 `tts_event` /
`tts_request_id`；可调参数经构造注入（`http_client` / `reconnect_backoff_s`）。
消费方零牵动：cli.py 唯一构造点不带新参数，行为语义零变化。"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx
import websockets
from websockets.asyncio.client import ClientConnection

from embodied_agent.logging_utils import logged
from embodied_agent.net.http import new_async_client
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS
from embodied_agent.speech.backoff import Backoff

_log = logging.getLogger(__name__)


class SpeechClient:
    """Agent 端的语音交互客户端。

    连接 PC 语音服务（FastAPI）的 WebSocket 事件流和 HTTP TTS 接口。
    断线后会自动重连，语音服务为可选模块。
    """

    def __init__(
        self,
        base_url: str = DEFAULT_SPEECH_ENDPOINTS.pc_url,
        assets_dir: str = "./assets/speech",
        logger=None,
        *,
        http_client=None,
        reconnect_backoff_s: float | None = None,
    ):
        # 兼容裸主机写法："localhost:8765" → 自动补 http://
        if "://" not in base_url:
            base_url = "http://" + base_url
        self._base_url = base_url.rstrip("/")
        self._logger = logger  # AgentLogger | None
        self._assets_dir = Path(assets_dir)
        # 复用连接，避免每次播报重建；工厂共享 SSLContext 消除构造暗账（issue #355）
        # http_client 构造注入（测试传受控 fake；None 时走内部现行为建 httpx 异步客户端）
        self._http = http_client if http_client is not None else new_async_client(timeout=30.0)
        self._ws = None
        self._listen_task: asyncio.Task | None = None
        self._connected = False

        self._wakeup_callbacks: list[Callable] = []
        self._asr_callbacks: list[Callable[[str], None]] = []
        self._asr_failed_callbacks: list[Callable[[dict], None]] = []
        self._tts_finished_callbacks: list[Callable] = []
        self._connection_change_callbacks: list[Callable[[bool], None]] = []

        self.tts_event = asyncio.Event()
        self.tts_request_id: str | None = None  # 本次播报的 request_id，tts.finished 按它精确匹配

        self._stop_event = asyncio.Event()
        self._reconnect_task: asyncio.Task | None = None
        self._reconnect_lock = asyncio.Lock()
        # 重连退避等待覆盖（测试注入 0 免真实等待；None 用 Backoff 节拍）
        self._reconnect_backoff_s = reconnect_backoff_s
        # 事件分发队列：listen 只入队不执行回调，避免业务回调阻塞事件读取（死锁修复）
        self._dispatch_queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._dispatch_task: asyncio.Task | None = None

    # ─── 连接 ───

    async def connect(self) -> bool:
        """连接 /v1/events WebSocket。

        立即尝试一次；无论成败都会启动后台重连任务，确保后续断线可恢复。
        语音为可选服务：初始连不上不会抛异常，文字指令仍可用。
        """
        if self._connected:
            return True

        self._stop_event.clear()
        ok = await self.connect_once()
        # 启动后台重连循环（如果还没启动）
        async with self._reconnect_lock:
            if self._reconnect_task is None or self._reconnect_task.done():
                self._reconnect_task = asyncio.create_task(self._reconnect_loop())
        # 启动事件分发循环（如果还没启动）
        if self._dispatch_task is None or self._dispatch_task.done():
            self._dispatch_task = asyncio.create_task(self.dispatch_loop())
        return ok

    async def disconnect(self) -> None:
        """断开连接并停止自动重连。"""
        self._stop_event.set()
        await self._close_ws()
        if self._listen_task is not None:
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass
            self._listen_task = None
        async with self._reconnect_lock:
            if self._reconnect_task is not None:
                self._reconnect_task.cancel()
                try:
                    await self._reconnect_task
                except asyncio.CancelledError:
                    pass
                self._reconnect_task = None
        if self._dispatch_task is not None:
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass
            self._dispatch_task = None
        await self._http.aclose()
        self.set_connected(False)

    @property
    def base_url(self) -> str:
        """当前语音服务地址（只读）。"""
        return self._base_url

    @property
    def ws(self) -> ClientConnection | None:
        """当前 WebSocket 连接（只读；未连接为 None）。"""
        return self._ws

    @property
    def reconnect_pending(self) -> bool:
        """后台重连任务是否已创建（重连循环存活即 True，只读）。"""
        return self._reconnect_task is not None

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def apply_config(self, base_url: str) -> None:
        """热更新语音服务地址：变了就断开当前连接，靠自动重连循环接新地址。"""
        if "://" not in base_url:
            base_url = "http://" + base_url
        base_url = base_url.rstrip("/")
        if base_url == self._base_url:
            return
        self._base_url = base_url
        await self._close_ws()
        # 旧 listen 退出时 self._ws 已是 None，不会重复清理；手动置位触发重连循环
        self.set_connected(False)

    # ─── 输出（让机器人说话） ───

    @logged("speech")
    async def speak(self, text: str) -> None:
        """POST /v1/tts，让机器人播报文本。"""
        await self._post_tts(text)

    @logged("speech")
    async def speak_file(self, wav_path: str) -> None:
        """播放预合成的 WAV 文件（通过 TTS 接口发送文件路径标记）。

        语音服务端识别 .wav 后缀时直接播放文件，不走合成。
        """
        await self._post_tts(f"__file__:{wav_path}")

    async def _post_tts(self, text: str) -> None:
        """发送 TTS 请求。request_id 记录供 tts.finished 精确匹配。

        服务不可达 / HTTP 错误时不抛异常（语音为可选模块），立即置位
        tts_event 让 wait_for_tts_done 不白等 30s。
        """
        self.tts_request_id = str(uuid.uuid4())
        self.tts_event.clear()
        try:
            resp = await self._http.post(
                f"{self._base_url}/v1/tts",
                json={
                    "request_id": self.tts_request_id,
                    "text": text,
                    "backend": "piper",
                    "voice": "default",
                    "interrupt_policy": "cancel_on_wakeup",
                },
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            # 服务不可达 / 响应超时（如语音服务卡死）都不抛异常：语音为可选模块，
            # 置位 tts_event 让 wait_for_tts_done 不白等，主流程继续
            _log.warning("TTS 请求失败：语音服务不可达或响应超时 (%s)", exc)
            self.tts_event.set()
            return
        if resp.status_code >= 400:
            _log.error("TTS 请求被拒绝: HTTP %s %s", resp.status_code, resp.text[:200])
            self.tts_event.set()

    @logged("speech")
    async def cancel_speak(self) -> None:
        """打断当前播报。服务不可达 / 响应超时（如语音服务事件循环冻结）不抛异常，
        与 _post_tts 同口径（语音为可选模块，停止/复位事务不得被拖垮）；
        置位 tts_event 让卡在 wait_for_tts_done 的消费协程立即放行（与
        tts.cancelled 事件同语义：取消总解开等待）。"""
        try:
            resp = await self._http.post(
                f"{self._base_url}/v1/tts/cancel",
                json={"request_id": str(uuid.uuid4()), "cancel_source": "agent"},
                timeout=10.0,
            )
            if resp.status_code >= 400:
                _log.warning("TTS cancel 被拒绝: HTTP %s", resp.status_code)
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            _log.warning("TTS cancel 失败：语音服务不可达或响应超时 (%s)", exc)
            self.tts_event.set()

    # ─── 输入（监听事件） ───

    def on_wakeup(self, callback: Callable) -> None:
        """注册唤醒回调。"""
        self._wakeup_callbacks.append(callback)

    def on_asr_result(self, callback: Callable[[str], None]) -> None:
        """注册 ASR 结果回调。"""
        self._asr_callbacks.append(callback)

    def on_asr_failed(self, callback: Callable[[dict], None]) -> None:
        """注册 ASR 失败回调（payload = asr.failed 事件原始字段：error_code/message/retryable 等）。"""
        self._asr_failed_callbacks.append(callback)

    def on_tts_finished(self, callback: Callable) -> None:
        """注册播报完成回调。"""
        self._tts_finished_callbacks.append(callback)

    def on_connection_change(self, callback: Callable[[bool], None]) -> None:
        """注册连接状态变化回调（connected: bool）。"""
        self._connection_change_callbacks.append(callback)

    # ─── 等待 ───

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        """等待当前播报完成（tts.finished 按 request_id 精确匹配）。"""
        try:
            await asyncio.wait_for(self.tts_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # ─── 内部 ───

    def set_connected(self, connected: bool) -> None:
        """更新连接状态并通知 connection_change 回调（公开：测试/组合根可驱动）。"""
        if self._connected == connected:
            return
        self._connected = connected
        for cb in self._connection_change_callbacks:
            try:
                result = cb(connected)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
            except Exception:  # noqa: BLE001
                _log.exception("connection_change callback failed")

    async def connect_once(self) -> bool:
        """尝试建立一次 WebSocket 连接。成功返回 True。"""
        ws_url = self._base_url.replace("http://", "ws://").replace("https://", "wss://") + "/v1/events"
        try:
            ws = await websockets.connect(ws_url)
            self._ws = ws
            self._listen_task = asyncio.create_task(self.listen(ws))
            self.set_connected(True)
            _log.info("语音服务 WebSocket 已连接: %s", ws_url)
            return True
        except (OSError, EOFError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as exc:
            _log.debug("语音服务连接失败: %s", exc)
            return False

    async def _close_ws(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
            self._ws = None

    async def _reconnect_loop(self) -> None:
        """断线后自动重连，指数退避（Backoff），无限重试。"""
        backoff = Backoff()
        while not self._stop_event.is_set():
            if not self._connected:
                if await self.connect_once():
                    backoff.reset()
                else:
                    # 退避等待可经构造注入覆盖（测试注入 0 免真实等待；None 用 Backoff 节拍）
                    wait_s = backoff.current if self._reconnect_backoff_s is None else self._reconnect_backoff_s
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
                    except asyncio.TimeoutError:
                        pass
                    backoff.bump()
                    continue
            # 已连接时等待停止事件，避免空转；断线时 listen 会设置 _connected=False
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def listen(self, ws) -> None:
        """持续监听 WebSocket 事件。只入队分发，绝不在此执行回调（防死锁）。

        ws 以参数持有本连接：快速重连后，旧 listen 的清理不得误动新连接。
        """
        try:
            async for raw in ws:
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    _log.warning("收到无法解析的语音事件: %r", raw)
                    continue
                event_type = data.get("event", "")
                if event_type == "wakeup.detected":
                    self._enqueue_event(("wakeup", None))
                elif event_type == "asr.final":
                    self._enqueue_event(("asr", data.get("text", "")))
                elif event_type == "asr.failed":
                    # 引擎失败事件（服务端无法初始化/识别器未加载，issue #1058）：原样透传事件字段
                    self._enqueue_event(("asr_failed", data))
                elif event_type == "tts.finished":
                    # 按 request_id 精确匹配：上一段迟到的 finished 不得解开本次等待
                    if data.get("session_id") == self.tts_request_id:
                        self.tts_event.set()
                        self._enqueue_event(("tts_finished", None))
                elif event_type == "tts.cancelled":
                    self.tts_event.set()
        except websockets.ConnectionClosed:
            _log.info("语音服务 WebSocket 断开，将自动重连")
        except asyncio.CancelledError:
            pass
        finally:
            # 仅当当前连接仍是本连接时才清理（重连后 self._ws 已是新连接）
            if self._ws is ws:
                self.set_connected(False)
                await self._close_ws()

    def _enqueue_event(self, item) -> None:
        """入队分发事件。队列有界：满时丢弃最旧（新事件优先，防回调慢导致无限堆积）。"""
        if self._dispatch_queue.full():
            try:
                self._dispatch_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._dispatch_queue.put_nowait(item)

    async def dispatch_loop(self) -> None:
        """顺序分发事件到业务回调。独立于 listen 运行，回调耗时不影响事件读取。"""
        while True:
            kind, payload = await self._dispatch_queue.get()
            try:
                if kind == "wakeup":
                    for cb in self._wakeup_callbacks:
                        result = cb()
                        if asyncio.iscoroutine(result):
                            await result
                elif kind == "asr":
                    for cb in self._asr_callbacks:
                        result = cb(payload)
                        if asyncio.iscoroutine(result):
                            await result
                elif kind == "asr_failed":
                    for cb in self._asr_failed_callbacks:
                        result = cb(payload)
                        if asyncio.iscoroutine(result):
                            await result
                elif kind == "tts_finished":
                    for cb in self._tts_finished_callbacks:
                        result = cb()
                        if asyncio.iscoroutine(result):
                            await result
            except Exception:  # noqa: BLE001 - 单个回调异常不中断分发
                _log.exception("语音事件回调执行失败: %s", kind)
