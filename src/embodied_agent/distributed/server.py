"""分布式竞赛 TCP 服务端。

AI 盒子做语音（唤醒+ASR+TTS），通过 TCP Socket 连接 PC。
PC 做主控（Socket 服务端），接收盒子的语音指令文本，触发 Agent 事件，
任务结果通过同一连接回传给盒子播报。

实现 SpeechProtocol 接口，AgentOrchestrator 无感知切换。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from pathlib import Path

from embodied_agent.distributed.protocol import (
    DecodeError,
    Message,
    MessageType,
    create_speak_file,
    create_speak_text,
    decode_message,
    encode_message,
)
from embodied_agent.logging_utils import logged

_log = logging.getLogger(__name__)

_HEARTBEAT_TIMEOUT = 30.0  # 盒子心跳超时（秒），超过判定离线
_RECONNECT_GRACE = 2.0  # 盒子断线后等待重连的宽限时间


class DistributedServer:
    """asyncio TCP 服务端，实现 SpeechProtocol 接口。

    生命周期：
    1. start() — 启动 TCP 服务端，等待盒子连接
    2. 盒子连接后，接收 voice_command / wakeup_detected / heartbeat 消息
    3. Agent 调 speak/speak_file → 发送 speak_text/speak_file 给盒子
    4. 盒子播报完成后回传 tts_finished → 解开 wait_for_tts_done
    5. 盒子断线后自动等待重连
    """

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 8766,
        assets_dir: str = "./assets/speech",
        logger=None,
    ):
        self._host = host
        self._port = port
        self._assets_dir = Path(assets_dir)
        self._logger = logger  # AgentLogger | None

        # 盒子连接状态
        self._server: asyncio.Server | None = None
        self._box_writer: asyncio.StreamWriter | None = None
        self._box_reader: asyncio.StreamReader | None = None
        self._box_connected = False
        self._box_addr: str = ""
        self._write_lock = asyncio.Lock()  # 串行化对盒子的写入

        # 回调注册（与 SpeechClient 接口一致）
        self._wakeup_callbacks: list[Callable] = []
        self._asr_callbacks: list[Callable[[str], None]] = []
        self._tts_finished_callbacks: list[Callable] = []
        self._connection_change_callbacks: list[Callable[[bool], None]] = []

        # TTS 等待
        self._tts_event = asyncio.Event()
        self._tts_request_id: str | None = None

        # 心跳
        self._last_heartbeat = asyncio.get_event_loop().time() if asyncio.get_event_loop().is_running() else 0.0

        self._stop_event = asyncio.Event()
        self._watchdog_task: asyncio.Task | None = None

        # ─── 语音状态跟踪（用于 Web 实时显示）───
        # 状态机：idle → listening → wakeup → recording → thinking → speaking → idle
        self._voice_state = "idle"  # 当前语音状态
        self._voice_detail = ""     # 状态详情（如识别到的文本）
        self._state_callbacks: list[Callable[[str, str], None]] = []  # 状态变化回调

    # ─── SpeechProtocol 接口 ───

    @property
    def is_connected(self) -> bool:
        """盒子是否已连接。"""
        return self._box_connected

    def on_wakeup(self, callback: Callable) -> None:
        self._wakeup_callbacks.append(callback)

    def on_asr_result(self, callback: Callable[[str], None]) -> None:
        self._asr_callbacks.append(callback)

    def on_tts_finished(self, callback: Callable) -> None:
        self._tts_finished_callbacks.append(callback)

    def on_connection_change(self, callback: Callable[[bool], None]) -> None:
        self._connection_change_callbacks.append(callback)

    def on_voice_state_change(self, callback: Callable[[str, str], None]) -> None:
        """注册语音状态变化回调（用于 Web 实时显示）。

        callback(state: str, detail: str)
        state: idle/listening/wakeup/recording/thinking/speaking/error
        detail: 状态详情（如识别到的文本、错误信息）
        """
        self._state_callbacks.append(callback)

    def _set_voice_state(self, state: str, detail: str = "") -> None:
        """更新语音状态并广播给所有回调。"""
        if self._voice_state == state and self._voice_detail == detail:
            return
        self._voice_state = state
        self._voice_detail = detail
        self._log("distributed", "voice_state", f"{state}: {detail}" if detail else state)
        for cb in self._state_callbacks:
            try:
                result = cb(state, detail)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
            except Exception:  # noqa: BLE001
                _log.exception("voice_state callback failed")

    @logged("distributed")
    async def speak(self, text: str) -> None:
        """让盒子播报文本。"""
        self._set_voice_state("speaking", text[:50])  # 截取前50字避免过长
        await self._send_to_box(create_speak_text(text, request_id=self._new_request_id()))

    # 预合成 WAV 文件名 → 中文文本映射
    # 分布式模式下盒子没有这些文件，改用 TTS 合成
    _WAV_TEXT_MAP = {
        "all_done.wav": "所有任务已完成",
        "card_failed.wav": "任务卡识别失败，请重试",
        "not_clear.wav": "没有听清，请再说一遍",
        "start_task1.wav": "开始执行任务一，场景识别",
        "start_task2.wav": "开始执行任务二，智能装配",
        "stopped.wav": "任务已停止",
        "task_done.wav": "任务已完成",
        "wakeup_reply.wav": "我已就绪，请下达指令",
    }

    @logged("distributed")
    async def speak_file(self, wav_path: str) -> None:
        """让盒子播放预合成的 WAV 文件。

        分布式模式下盒子端没有预合成文件，改为把文件名映射成中文文本，
        通过 speak_text 发给盒子 TTS 合成播报。
        """
        # 提取文件名
        filename = Path(wav_path).name
        text = self._WAV_TEXT_MAP.get(filename)
        if text:
            # 找到映射，用文本 TTS 代替文件播放
            self._set_voice_state("speaking", text)
            await self._send_to_box(create_speak_text(text, request_id=self._new_request_id()))
        else:
            # 未映射的文件，回退到发文件路径（盒子端可能有自己的音频文件）
            _log.warning("未映射的语音文件: %s，尝试直接发送文件路径", filename)
            self._set_voice_state("speaking", filename)
            await self._send_to_box(create_speak_file(filename, request_id=self._new_request_id()))

    @logged("distributed")
    async def cancel_speak(self) -> None:
        """打断当前播报（目前不支持，盒子端没有打断命令）。"""
        _log.debug("cancel_speak 在分布式模式下暂不支持")

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        """等待盒子播报完成。"""
        try:
            await asyncio.wait_for(self._tts_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def apply_config(self, base_url: str) -> None:
        """热更新：分布式模式下地址由 config 的 distributed_listen_host/port 控制，
        此方法为接口兼容，不做实际操作。"""
        pass

    # ─── 服务端生命周期 ───

    async def start(self) -> bool:
        """启动 TCP 服务端。立即返回 True（监听成功）；盒子连接异步发生。"""
        if self._server is not None:
            return True
        try:
            self._server = await asyncio.start_server(
                self._handle_box_connection,
                host=self._host,
                port=self._port,
            )
        except OSError as exc:
            self._log("distributed", "start_fail", f"TCP 监听失败 {self._host}:{self._port}: {exc}")
            return False
        self._stop_event.clear()
        self._log("distributed", "start", f"分布式服务端监听 {self._host}:{self._port}，等待 AI 盒子连接")
        # 启动心跳看门狗
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._heartbeat_watchdog())
        return True

    async def stop(self) -> None:
        """停止服务端。"""
        self._stop_event.set()
        await self._disconnect_box()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except asyncio.CancelledError:
                pass
            self._watchdog_task = None

    async def probe(self) -> tuple[bool, str]:
        """探活：盒子是否已连接。"""
        if self._box_connected:
            return True, f"AI 盒子已连接 {self._box_addr}"
        return False, "AI 盒子未连接"

    # ─── 盒子连接处理 ───

    async def _handle_box_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """处理盒子连接（每个连接一个协程）。"""
        peer = writer.get_extra_info("peername")
        addr = f"{peer[0]}:{peer[1]}" if peer else "unknown"
        self._log("distributed", "box_connect", f"AI 盒子连接: {addr}")

        # 如果已有盒子连接，拒绝新连接（单盒子架构）
        if self._box_connected:
            self._log("distributed", "box_reject", f"已有盒子连接，拒绝新连接: {addr}")
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            return

        self._box_reader = reader
        self._box_writer = writer
        self._box_addr = addr
        self._set_connected(True)
        self._last_heartbeat = asyncio.get_event_loop().time()

        try:
            await self._read_loop(reader)
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _log.exception("盒子连接处理异常")
        finally:
            await self._disconnect_box()
            self._log("distributed", "box_disconnect", f"AI 盒子断开: {addr}")

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        """持续读取盒子消息。"""
        while not self._stop_event.is_set():
            line = await reader.readline()
            if not line:
                break
            try:
                msg = decode_message(line)
            except DecodeError as exc:
                _log.warning("消息解码失败: %s (raw=%r)", exc, line[:200])
                continue
            await self._dispatch_message(msg)

    async def _dispatch_message(self, msg: Message) -> None:
        """分发盒子消息到回调。"""
        if msg.msg_type == MessageType.VOICE_COMMAND:
            command = msg.data.get("command", "")
            self._log("distributed", "voice_command", f"语音指令: {command}")
            self._set_voice_state("thinking", command)  # 收到指令，Agent 处理中
            for cb in self._asr_callbacks:
                result = cb(command)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)

        elif msg.msg_type == MessageType.WAKEUP_DETECTED:
            word = msg.data.get("wakeup_word", "")
            self._log("distributed", "wakeup", f"唤醒检测: {word}")
            self._set_voice_state("wakeup", word)  # 唤醒成功
            for cb in self._wakeup_callbacks:
                result = cb()
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)

        elif msg.msg_type == MessageType.HEARTBEAT:
            self._last_heartbeat = asyncio.get_event_loop().time()

        elif msg.msg_type == MessageType.TTS_FINISHED:
            req_id = msg.data.get("request_id", "")
            if req_id == self._tts_request_id:
                self._tts_event.set()
                self._set_voice_state("idle")  # 播报完成，回到待机
                for cb in self._tts_finished_callbacks:
                    result = cb()
                    if asyncio.iscoroutine(result):
                        asyncio.create_task(result)

        else:
            _log.debug("未处理的消息类型: %s", msg.msg_type)

    # ─── 写入盒子 ───

    async def _send_to_box(self, msg: Message) -> None:
        """发送消息给盒子。盒子未连接时静默丢弃（语音为可选模块）。"""
        if not self._box_connected or self._box_writer is None:
            _log.debug("盒子未连接，丢弃消息: %s", msg.msg_type.value)
            self._tts_event.set()  # 不白等
            return
        data = encode_message(msg)
        try:
            async with self._write_lock:
                self._box_writer.write(data)
                await self._box_writer.drain()
        except (ConnectionResetError, BrokenPipeError, OSError) as exc:
            _log.warning("发送给盒子失败: %s", exc)
            self._tts_event.set()
            await self._disconnect_box()

    # ─── 心跳看门狗 ───

    async def _heartbeat_watchdog(self) -> None:
        """监控盒子心跳，超时判定离线。"""
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                pass
            if not self._box_connected:
                continue
            now = asyncio.get_event_loop().time()
            if now - self._last_heartbeat > _HEARTBEAT_TIMEOUT:
                self._log("distributed", "heartbeat_timeout", f"AI 盒子心跳超时（{_HEARTBEAT_TIMEOUT}s），判定离线")
                await self._disconnect_box()

    # ─── 内部辅助 ───

    def _new_request_id(self) -> str:
        self._tts_request_id = str(uuid.uuid4())
        self._tts_event.clear()
        return self._tts_request_id

    def _set_connected(self, connected: bool) -> None:
        if self._box_connected == connected:
            return
        self._box_connected = connected
        for cb in self._connection_change_callbacks:
            try:
                result = cb(connected)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
            except Exception:  # noqa: BLE001
                _log.exception("connection_change callback failed")

    async def _disconnect_box(self) -> None:
        """断开当前盒子连接。"""
        self._set_connected(False)
        if self._box_writer is not None:
            try:
                self._box_writer.close()
                await self._box_writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._box_writer = None
        self._box_reader = None
        self._box_addr = ""
        # 断线时解开 TTS 等待，避免主流程卡住
        self._tts_event.set()

    def _log(self, module: str, action: str, data: str) -> None:
        if self._logger:
            self._logger.log(module, action, data)
        else:
            _log.info("[%s] %s: %s", module, action, data)
