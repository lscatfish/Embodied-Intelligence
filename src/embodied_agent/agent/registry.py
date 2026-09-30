# SPDX-License-Identifier: Apache-2.0
"""任务注册表（issue #398）：任务定义的唯一登记表。

加新任务的仪式收敛为：写任务类（继承 BaseTask、设 name）+ AgentState 加枚举值 +
TASK_SPECS 加一行——orchestrator 的执行状态集/意图分支/完成判定与 intent 的
fuzzy 关键词全部从本表派生，不再各自特判。

TASK_SPECS 的顺序即 fuzzy 关键词匹配顺序（intent.py 的 stop/reset 两个非任务意图
排在本表之前，优先级不变）。name 同时是日志前缀、task_image 会话 kind 与
AI 意图词（ai/client.py 返回的 intent 字符串与本表 name 对应）。

防循环 import 纪律：本模块位于 agent/ 顶层，可 import tasks；tasks 不得 import 本模块。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, BaseTask, SceneRecognitionTask
from embodied_agent.agent.tasks.assembly.recovery import AssemblyRecovery
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.agent.tasks.visual_search import VisualSearcher
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.optical_centering import CenteredMeasurement


@dataclass(frozen=True)
class TaskSpec:
    """一个任务的登记项。"""

    name: str  # "task1"/"task2"：日志前缀、task_image 会话 kind、AI 意图词共用
    executing_state: AgentState  # 任务执行中的状态机状态
    fuzzy_keywords: tuple[str, ...]  # fuzzy 兜底关键词（顺序即匹配顺序）
    start_asset: str  # 启动前播报的预合成语音文件名
    factory: Callable[..., BaseTask]  # 生产工厂（task2 接受 preset_steps 注入式命令关键字）


def task2_factory(ctx: AgentContext, *, preset_steps: list[AssemblyTask] | None = None) -> BaseTask:
    """task2 生产装配工厂（issue #429 显式接线）。

    板位姿跟随 + 反应式视觉搜索经构造期接线；归中双拍（issue #673）三处测量经
    ``CenteredMeasurement`` 统一入口（开关 task_optical_centering_enabled 内部
    热读）；恢复协调（工包 F #1815）持块异常原位归还/深查恒接线，归还复检
    复用同一 ``CenteredMeasurement`` 实例（总评审 F2：与步级 S+H/S+2H 复检
    同口径）。

    ``preset_steps``（注入式命令，2026-09-30 用户裁决）：清单直给时 runner
    跳过任务卡拍照与 AI 解析；生产链路（语音/文字）不传，恒走拍照解析。
    """
    measurement = CenteredMeasurement(
        robot=ctx.robot,
        vision=ctx.vision,
        config=ctx.config,
        log=lambda action, message: ctx.log("agent", action, message),
    )
    return AssemblyTaskRunner(
        ctx,
        ctx.cancel,
        preset_steps=preset_steps,
        board_follow=BoardPoseFollower(robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace),
        visual_search=VisualSearcher(
            robot=ctx.robot,
            vision=ctx.vision,
            workspace=ctx.workspace,
            log=ctx.log,
            cancel=ctx.cancel,
            stations=ctx.stations,
        ),
        measurement=measurement,
        recovery=AssemblyRecovery(
            robot=ctx.robot,
            vision=ctx.vision,
            log=ctx.log,
            cancel=ctx.cancel,
            workspace=ctx.workspace,
            measurement=measurement,
            stations=ctx.stations,
        ),
    )


TASK_SPECS: tuple[TaskSpec, ...] = (
    TaskSpec(
        name="task1",
        executing_state=AgentState.EXECUTING_TASK1,
        fuzzy_keywords=("场景", "识别", "任务一", "任务1", "拍照", "看看", "观察", "描述"),
        start_asset="start_task1.wav",
        factory=lambda ctx: SceneRecognitionTask(ctx, ctx.cancel),
    ),
    TaskSpec(
        name="task2",
        executing_state=AgentState.EXECUTING_TASK2,
        fuzzy_keywords=("装配", "组装", "任务二", "任务2", "放置", "抓取", "方块", "开始"),
        start_asset="start_task2.wav",
        factory=task2_factory,
    ),
)

TASK_SPECS_BY_NAME: dict[str, TaskSpec] = {spec.name: spec for spec in TASK_SPECS}
