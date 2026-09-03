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
from pathlib import Path

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.profile import CONFIG_RELATIVE_PATH, ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, BaseTask, SceneRecognitionTask
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter


@dataclass(frozen=True)
class TaskSpec:
    """一个任务的登记项。"""

    name: str  # "task1"/"task2"：日志前缀、task_image 会话 kind、AI 意图词共用
    executing_state: AgentState  # 任务执行中的状态机状态
    fuzzy_keywords: tuple[str, ...]  # fuzzy 兜底关键词（顺序即匹配顺序）
    start_asset: str  # 启动前播报的预合成语音文件名
    factory: Callable[[AgentContext], BaseTask]


def _make_task2(ctx: AgentContext) -> BaseTask:
    """task2 生产装配工厂（issue #429 → #1333 W3b v2 → #1340 §7/§10）。

    观察域 explorer（bootstrap 与单步采帧唯一 I/O 编排）+ 板位姿触发裁决 +
    高度域（``BlockHeightService`` 本局会话唯一状态拥有者 + builder 开局建档/
    按需补测）构造期显式接线；Runner/executor 深模块窄依赖由 ctx 核心服务装配。
    高度组合点 = task factory 显式构造后注入（§10 二选一之一；Builder 的多目
    运动端口以 ``TaskMotionMultiviewAdapter`` 在此适配，开局建档源区 area=source）。
    """
    explorer = ObservationExplorer(
        robot=ctx.robot,
        vision=ctx.vision,
        workspace=ctx.workspace,
        sites=ctx.sites,
        log=ctx.log,
        cancel=ctx.cancel,
    )
    heights = BlockHeightService(
        ManualHeightProfileStore(Path("runtime_config") / CONFIG_RELATIVE_PATH),
    )
    return AssemblyTaskRunner(
        ctx,
        ctx.cancel,
        explorer=explorer,
        board_follow=BoardPoseFollower(ctx.workspace),
        heights=heights,
        height_builder=BlockHeightCatalogBuilder(
            explorer=explorer,
            multiview=ctx.multiview,
            heights=heights,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            multiview_motion_factory=lambda motion: TaskMotionMultiviewAdapter(motion, ctx.robot, area="source"),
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
        factory=_make_task2,
    ),
)

TASK_SPECS_BY_NAME: dict[str, TaskSpec] = {spec.name: spec for spec in TASK_SPECS}
