# SPDX-License-Identifier: Apache-2.0
"""Agent 上下文：组合根装配的核心服务容器，传给 orchestrator 与任务协调者。

任务二深模块（单步执行/板跟随/视觉搜索/建档）不再接收本容器，改为构造期
显式窄依赖（issue #429）；取消检查点统一由任务对象持有的 CancellationGuard
提供，本容器不再代理 check_cancel。
"""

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
    from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
    from embodied_agent.agent.height.service import BlockHeightService
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.observation.sites import ObservationSiteStore
    from embodied_agent.agent.tray_profile.store import TrayProfileStore
    from embodied_agent.vision.multiview import MultiViewHeightMeasurement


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
    """orchestrator 与任务协调者的运行上下文（核心服务束）。"""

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
    # 观察点配置 v2（issue #1333 grilling 1/7）：观察域（explorer/单步链路）
    # 与任务工厂经本字段装配 ObservationExplorer / AssemblyStepExecutor 的观察点
    sites: ObservationSiteStore
    # 逐实例多目高度测量（issue #1332）：块测量唯一来源，组合根装配生产实现
    multiview: MultiViewHeightMeasurement
    gui: GuiProtocol | None = None
    # 日志入口唯一消费者是下方 log() 代理：深模块经构造期注入 ctx.log 绑定，
    # 不再经本容器读 logger（issue #429）；None = 静默丢弃（语义不变）
    logger: LoggerProtocol | None = None
    cancel: CancellationGuard = field(default_factory=CancellationGuard)
    # 高度域组合根接线（#1364 组合根收敛，唯一组合点 = cli.py::serve）：正式任务二
    # （registry 任务工厂）、GUI API、Orchestrator 三处共享同一实例，禁止各自读盘
    # 缓存。None = 未接线（测试/独立使用），registry 任务工厂显式报错不兜底
    heights: BlockHeightService | None = None
    height_builder: BlockHeightCatalogBuilder | None = None
    # 观察域探索编排者：本局一 session 隐式重置（新 session_id 即清空会话状态），
    # 与 height_builder 同源共享（builder 开局建档/补测与 runner 单步采帧同一会话）
    explorer: ObservationExplorer | None = None
    # W1 #1376：静态托盘构型档案唯一 store，组合根注入；None = 未接线（测试边界）。
    # 静态档案与每局动态基线分离（动态基线归后续批次），运行时禁止经此学习/覆盖档案
    tray_profiles: TrayProfileStore | None = None

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        if self.logger:
            self.logger.log(module, action, data, level)

    def asset(self, filename: str) -> str:
        """预合成语音文件路径。"""
        from pathlib import Path

        return str(Path(self.config.speech_assets_dir) / filename)
