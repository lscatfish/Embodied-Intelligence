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

    async def apply_config(self, changed_keys: set[str]) -> list[str]:
        """把 config 最新值热更新到各服务对象（Web 保存配置后调用）。

        标量参数（AI/速度/偏移等）立即生效；连接参数（host/port/url）变了自动重连；
        结构性参数（robot_mode、web/日志端口）无法热更新，返回字段名提示需重启。
        """
        cfg = self.config
        restart: list[str] = []

        # AI 大模型：标量直换，连接参数变化重建底层 client（轻量）
        self.ai.apply_config(
            base_url=cfg.ai_base_url,
            model=cfg.ai_model,
            max_tokens=cfg.ai_max_tokens,
            temperature=cfg.ai_temperature,
            timeout_s=cfg.ai_timeout_s,
            api_key=cfg.ai_api_key,
        )
        # 语音服务地址：断开靠自动重连接新地址
        await self.speech.apply_config(cfg.speech_url)
        # 视觉：host/port 变化自动重连一次
        await self.vision.apply_config(
            host=cfg.vision_host,
            port=cfg.vision_port,
            timeout=cfg.vision_timeout,
            image_dir=cfg.image_dir,
        )
        # 机器人：client 模式断开即惰性重连；server 模式 accept 循环需重启
        if not await self.robot.apply_config(host=cfg.robot_host, port=cfg.robot_port):
            restart.append("robot_host/robot_port（server 模式）")
        # 固定偏移：仅当用户显式改了 compensation_* 才同步（校核 offset.json 的运行时偏移优先）
        if changed_keys & {"compensation_dx", "compensation_dy", "compensation_dz", "compensation_dr"}:
            self.transform.set_offset(
                cfg.compensation_dx, cfg.compensation_dy, cfg.compensation_dz, cfg.compensation_dr
            )
        # 结构性参数：accept 循环 / Web 服务端口需重启
        restart.extend(k for k in ("robot_mode", "web_port", "log_ingest_port") if k in changed_keys)
        return restart
