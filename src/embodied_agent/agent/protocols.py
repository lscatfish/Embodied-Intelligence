# SPDX-License-Identifier: Apache-2.0
"""AgentContext 依赖的 Protocol 定义（structural typing，零运行时开销，不引入导入环）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from embodied_agent.agent.state import AgentState
from embodied_agent.ai.models import AssemblyResult, IntentResult, SceneResult

if TYPE_CHECKING:
    # 仅类型标注引用（TaskActivity 定义在 tasks/task_activity.py，叶模块）；
    # 运行时 import 会经 tasks/__init__ → assembly_task → context → protocols 成环
    from embodied_agent.agent.tasks.task_activity import TaskActivity
    from embodied_agent.robot.motion_hub import MotionControlHub


@runtime_checkable
class SpeechProtocol(Protocol):
    """Agent 端语音客户端接口（SpeechClient 实现）。"""

    @property
    def is_connected(self) -> bool: ...

    def on_wakeup(self, callback: Callable) -> None: ...
    def on_asr_result(self, callback: Callable[[str], None]) -> None: ...
    def on_asr_failed(self, callback: Callable[[dict], None]) -> None: ...

    async def speak(self, text: str) -> None: ...
    async def speak_file(self, wav_path: str) -> None: ...
    async def cancel_speak(self) -> None: ...
    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool: ...
    async def apply_config(self, base_url: str) -> None: ...


@runtime_checkable
class AnnouncerProtocol(Protocol):
    """Agent 层播报唯一入口接口（speech.announcer.Announcer 实现，issue #340）。

    announce/announce_file fire-and-forget（入队即返）；announce_and_wait 系用于必须
    等播完的收口场景；cancel 清空未播队列并掐断在途播报（停止/复位/唤醒打断）。
    """

    def announce(self, text: str) -> None: ...
    def announce_file(self, wav_path: str) -> None: ...
    async def announce_and_wait(self, text: str) -> None: ...
    async def announce_file_and_wait(self, wav_path: str) -> None: ...
    async def wait_idle(self) -> None: ...
    async def cancel(self) -> None: ...


@runtime_checkable
class GuiProtocol(Protocol):
    """Web GUI 推送接口（GuiServer 实现）。"""

    motion_hub: MotionControlHub
    """统一运动控制 hub 单例（GuiServer 持有）；orchestrator 启动任务经它 activate("agent") 抢占运动权。"""

    def push_state(self, state: AgentState) -> None: ...
    def push_activity(self, activity: TaskActivity) -> None:
        """推送任务二 TaskActivity 结构化事件（issue #393）：GUI activity 投影的
        唯一事实源；push_progress / robot.progress 已退役并入 step_completed。"""
        ...

    def push_log(self, entry: dict) -> None: ...

    def begin_task_image_session(self, task_kind: str) -> None: ...


@runtime_checkable
class AIProtocol(Protocol):
    """Agent 端大模型客户端接口（AIClient 与双端点对冲 HedgedAIClient 均满足）。"""

    @property
    def model_name(self) -> str: ...

    async def recognize_intent(self, text: str) -> IntentResult: ...
    async def analyze_scene(self, image_path: str) -> SceneResult: ...
    async def parse_assembly(self, image_path: str) -> AssemblyResult: ...
    async def probe(self) -> bool: ...
    async def close(self) -> None: ...

    def apply_config(
        self, *, base_url: str, model: str, max_tokens: int, temperature: float, timeout_s: float, api_key: str
    ) -> None: ...


@runtime_checkable
class LoggerProtocol(Protocol):
    """方法级日志接口（AgentLogger 实现）。"""

    def log(self, module: str, action: str, data: str, level: str = "info") -> None: ...
