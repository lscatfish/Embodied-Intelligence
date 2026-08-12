"""Agent 上下文：所有服务对象 + 运行时状态的容器，传给任务对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.protocols import AnnouncerProtocol, GuiProtocol, LoggerProtocol, SpeechProtocol
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.service import RobotService
from embodied_agent.vision.service import VisionService

if TYPE_CHECKING:
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher


class TaskCancelledError(Exception):
    """任务被停止指令取消（协作式中止检查点抛出）。"""


class CancellationGuard:
    """协作式中止的单一拥有者：独占 cancel flag 与生命周期。

    checkpoint() 由任务对象在服务调用间调用（被请求取消则抛 TaskCancelledError）。
    cooperative flag（这里）+ preemptive task.cancel()（orchestrator）双机制：
    _run_task 统一 catch TaskCancelledError | asyncio.CancelledError，无需手动转换。
    生命周期由 orchestrator 在任务启停/取消/恢复时调 begin_task/end_task/request_cancel。
    """

    def __init__(self) -> None:
        self._cancel = False

    def checkpoint(self) -> None:
        """协作式中止检查点：被请求取消则抛 TaskCancelledError。"""
        if self._cancel:
            raise TaskCancelledError

    def begin_task(self) -> None:
        """任务启动前清零取消标记。"""
        self._cancel = False

    def end_task(self) -> None:
        """任务结束（正常/取消/异常）后清零，防止残留 flag 误取消下一任务。"""
        self._cancel = False

    def request_cancel(self) -> None:
        """请求取消（置 cooperative flag；preemptive task.cancel 由 orchestrator 发起）。"""
        self._cancel = True


@dataclass
class AgentContext:
    """任务对象的运行上下文。check_cancel 是协作式中止检查点。"""

    config: AppConfig
    speech: SpeechProtocol
    # 播报唯一入口（issue #340）：业务播报全部经它串行发出；speech 仅保留输入侧
    # （唤醒/ASR 回调、连接管理），业务代码不再直接调 speak
    announcer: AnnouncerProtocol
    vision: VisionService
    robot: RobotService
    motion: MotionManager
    ai: AIClient
    workspace: AssemblyWorkspace
    evidence: EvidenceStore
    gui: GuiProtocol | None = None
    logger: LoggerProtocol | None = None
    # 板位姿跟随（issue #273）：cli 装配后注入；None = 无触发器（旧行为）
    board_follow: BoardPoseFollower | None = None
    # 反应式视觉搜索（issue #341，ADR 0014）：cli 装配后注入；None = 不搜索（旧行为）
    visual_search: VisualSearcher | None = None
    cancel: CancellationGuard = field(default_factory=CancellationGuard)

    def check_cancel(self) -> None:
        """协作式中止检查点：任务对象在每个服务调用之间调用（委托 CancellationGuard）。"""
        self.cancel.checkpoint()

    def log(self, module: str, action: str, data: str) -> None:
        if self.logger:
            self.logger.log(module, action, data)

    def asset(self, filename: str) -> str:
        """预合成语音文件路径。"""
        from pathlib import Path

        return str(Path(self.config.speech_assets_dir) / filename)
