# SPDX-License-Identifier: Apache-2.0
"""语音客户端共享替身（issue #682）：Announcer 单测 / agent 流程 / step 装配 / 回放栈共用。

原四处 mock 变体收敛为单一 FakeSpeechClient（以 test_announcer 现实现为基底扩展）：
- test_announcer.py：可控节奏（auto_finish=False + hold/release_playback 测 FIFO/打断，gate 阻塞语义保留）；
- agent/step_testkit.py StepEnv：auto_finish=True 即发即完（speak 留痕 + wait 立即 True）；
- agent/test_agent_flow.py：emit_wakeup/emit_asr 触发注册回调驱动 orchestrator 事件链；
- replay/conftest.py：全 API 可用（回调注册后无人触发即无副作用）。

留痕：calls（("speak"|"file", payload) 严格时序）+ spoken/files 语义视图 + cancel_count。
命名同 step_testkit 先例（pytest 不采集非 test_* 文件）；speech 目录有 __init__.py，
跨目录引用须经 sys.path.insert 后 import。
"""

from __future__ import annotations

import asyncio


class FakeSpeechClient:
    """可控节奏的语音客户端 fake：记录调用序，播报完成由测试显式放行。"""

    def __init__(self, *, auto_finish: bool = True) -> None:
        self.calls: list[tuple[str, str]] = []  # ("speak"|"file", payload) 严格时序
        self.cancel_count = 0
        self.spoken: list[str] = []
        self.files: list[str] = []
        self._wakeup_cbs = []
        self._asr_cbs = []
        self._asr_failed_cbs = []
        self._auto_finish = auto_finish
        self._finish_gate = asyncio.Event()
        if auto_finish:
            self._finish_gate.set()

    @property
    def is_connected(self) -> bool:
        return True

    def on_wakeup(self, cb) -> None:
        self._wakeup_cbs.append(cb)

    def on_asr_result(self, cb) -> None:
        self._asr_cbs.append(cb)

    def on_asr_failed(self, cb) -> None:
        self._asr_failed_cbs.append(cb)

    async def speak(self, text: str) -> None:
        self.calls.append(("speak", text))
        self.spoken.append(text)

    async def speak_file(self, wav_path: str) -> None:
        self.calls.append(("file", wav_path))
        self.files.append(wav_path)

    async def cancel_speak(self) -> None:
        self.cancel_count += 1
        self._finish_gate.set()  # 掐断在途：等播完的协程立即放行

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        await self._finish_gate.wait()
        return True

    def hold_playback(self) -> None:
        """进入"播报中"状态：wait_for_tts_done 阻塞直到 release/cancel。"""
        self._finish_gate.clear()

    def release_playback(self) -> None:
        self._finish_gate.set()

    async def emit_wakeup(self) -> None:
        """测试驱动口：触发唤醒回调（orchestrator 事件链入口）。"""
        for cb in self._wakeup_cbs:
            await cb()

    async def emit_asr(self, text: str) -> None:
        """测试驱动口：触发识别结果回调。"""
        for cb in self._asr_cbs:
            await cb(text)

    async def emit_asr_failed(self, payload: dict) -> None:
        """测试驱动口：触发识别失败回调。"""
        for cb in self._asr_failed_cbs:
            await cb(payload)
