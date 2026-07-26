"""Agent 上下文：所有服务对象 + 运行时状态的容器，传给任务对象。"""

from __future__ import annotations

from dataclasses import dataclass, field

from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.protocols import GuiProtocol, LoggerProtocol, SpeechProtocol
from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig
from embodied_agent.robot.service import RobotService
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.service import VisionService, WorldState


class TaskCancelledError(Exception):
    """任务被停止指令取消（协作式中止检查点抛出）。"""


@dataclass
class AgentContext:
    """任务对象的运行上下文。check_cancel 是协作式中止检查点。"""

    config: AppConfig
    speech: SpeechProtocol
    vision: VisionService
    robot: RobotService
    ai: AIClient
    world: WorldState
    evidence: EvidenceStore
    transform: CoordinateTransform
    gui: GuiProtocol | None = None
    logger: LoggerProtocol | None = None
    cancel_flag: bool = field(default=False)

    def check_cancel(self) -> None:
        """协作式中止检查点：任务对象在每个服务调用之间调用。"""
        if self.cancel_flag:
            raise TaskCancelledError

    def log(self, module: str, action: str, data: str) -> None:
        if self.logger:
            self.logger.log(module, action, data)

    def asset(self, filename: str) -> str:
        """预合成语音文件路径。"""
        from pathlib import Path

        return str(Path(self.config.speech_assets_dir) / filename)
