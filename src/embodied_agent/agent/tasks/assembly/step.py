# SPDX-License-Identifier: Apache-2.0
"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次统一状态机（#1335 决议，
#1398 施工重排）：

``SOURCE_LOCATE → HEIGHT_RESOLVE → PICK → TARGET_CARRY_OBSERVE →
CARRY_CONFIRM + BOARD_RECHECK/SUPPORT_RECHECK → PLACE → RELATION_COMMIT → VERIFY``

1. SOURCE_LOCATE：每步抓取前在源区拍一帧（``_locate_source_instance`` 单帧唯一
   实例定位 + 身份连续性/MOVED 识别），用当前世界系位置和实例关联确认目标方块
   当前在哪里。
2. HEIGHT_RESOLVE：身份连续、位置可确认时复用开局高度档案（MANUAL=本局冻结人工
   块高、MULTIVIEW=当前实例有效多目高度）；源区帧发现 MOVED 时高度档案仍有效
   （#1397 同实例 moved/reappeared 保高）；只有身份中断（ambiguous=零/多候选
   失败）或档案缺失/UNRESOLVED 才经 ``_resolve_or_ensure`` 补测，未过质量闸
   不得抓取。
3. PICK：``_pick`` 组装抓取目标并执行 ``pick_block``——返回值只代表机械动作
   序列完成，不等价携带成功；携带状态由目标侧持块观察帧确认。抓取动作序列成功
   后冻结不可变 ``PickOrigin``（#1399：抓取时刻源区 XY/yaw/支撑平面/拍照位姿/
   证据/各 revision，携带失败恢复链「哪里拿的放哪里」消费）。
4. TARGET_CARRY_OBSERVE：抓取成功并抬升后，携带方块移动到独立 ``target_carry_obs``
   持块观察位（不默认复用空载 target_area_obs；可配置多候选，当前点视野不合格
   按失败次数换点）。
5. CARRY_CONFIRM + BOARD_RECHECK/SUPPORT_RECHECK：到位只拍一帧（``_observe_while_carrying``
   → ``_reobserve_carried_target``），同帧确认携带方块与当前托盘/承载方块——正常
   路径不默认双拍；机械臂保持安全持块姿态，结果完成前禁止下降释放。目标侧图像
   处理期间保持抬升；携带未确认（CARRIED_UNCONFIRMED）按失败次数原地复拍（上限
           ``STEP_MAX_FAILURES``，非 wall-clock 超时）；**抓取成功后的一切本步失败收口
           都进入携带失败恢复链**（#1335 §八 / 9-05 统一排期决议：``_return_or_release_recovery``
           原位优先放回 / 原位不可用则预配置安全释放位 / 明确掉落不释放，详见下方方法）。
           入槽：当前帧完成
           BOARD_UNCHANGED/BOARD_MOVED/BOARD_INCONSISTENT 裁决（``_board_recheck_gate``
           复用 #1339 板三态基建）；仅前两者质量通过后才计算槽目标，INCONSISTENT 禁止
           放置（本步失败收口，进入携带失败恢复链）。叠放：当前帧重新观测已确认落槽的承载
   方块顶面（CONFIRMED 落槽闸 + 步骤快照高度，不沿用原放置坐标或旧顶面状态）。
6. PLACE：入槽/叠放目标组装（``build_place_in_slot_target`` /
   ``build_place_on_block_target`` 单点）→ ``place_block``。
7. RELATION_COMMIT：放置释放成功、稳定等待、抬升无异常后提交关系（入槽
   ``record_block_on_slot``、叠放 ``record_block_on_block`` 独立表，不伪装成槽
   固连）；实例色登记与放置动作实例轨迹失效同旧。
8. VERIFY：``_confirm_placement``/``_confirm_stack_placement`` 复检四档，复检不
   重复执行放置。

高度链路（issue #1340 H5/#1362）：本模块不再默认多目测高——步骤高度来源由
调用方经 ``height_snapshot: StepHeightSnapshot`` 步级冻结传入（运动中不切换）；
源块先由 #1331 单帧定位到当前唯一实例（``_locate_source_instance``），再从
快照取高度（``_resolve_source_measurement``）；缺档（MULTIVIEW 模式）才调
Builder 补测（``ensure_instance``），补测结果直接作为本步前置数据消费，不回写
快照；MANUAL 缺档与补测失败 = HEIGHT_UNRESOLVED，两态互不静默兜底。动作换算
统一经 ``BlockHeightService.bind_to_observation``（顶面 = 支撑面接触高度 + 块
自身高度）：自由块支撑面 = 台面接触基准、槽内承载块 = 槽底接触基准。多目测量
与观察点列表只由 Builder 持有。

槽侧链路（issue #1333 W3b v2 + #1331 W6/#1358 + #1398 收敛到目标侧单帧）：
``_locate_tray``/``_confirm_placement`` 均调 ``explorer.observe_at_current`` 走
完整观察管线（采帧 → 归类 → 关联 → workspace 帧级原子提交 → 发布不可变快照），
本模块只消费发布快照。目标侧定位（入槽）只发生在携带观测帧（stage=carried_recheck）：
同色候选择主（先验最近）→ workspace.follow_trigger 三信号判定 → 无触发直用观测、
有触发交 BoardPoseFollower.resolve_from_classification 单口裁决；无先验且同色
候选不唯一 = 无可行托盘裁决返回 TRAY_POSE_UNCERTAIN（不再取首个兜底）。复检：
单帧板状态检查，不触发方块高度双目重测（块测量只发生在开局建档与抓取前缺档补测）。

携带中目标重观测（#1340 §六.2/§六.5 + #1380/#1373 W6 三态接入）：抓取后放置前
``_observe_while_carrying`` 在目标侧持块观察位单帧复核托盘/承载实体位置与携带
状态——只判位置不重测抓取块高度；目标不可解释 = 安全失败不放置（不消费旧坐标）。
消费发布快照前先过 ``_board_recheck_gate`` 板状态三态复核闸（``recheck_board_state``
单点判定）：UNCHANGED 复用目标、MOVED 观察链原子提交后按新基线重算放行、
INCONSISTENT 安全失败 TRAY_POSE_UNCERTAIN/TARGET_UNRESOLVED（矛盾帧不消费任何
坐标，保持抬升不释放，收口统一进携带失败恢复链）。携带状态目标侧照片确认（#1338 §6 通用条款，tray/block
同闸）：可见被携带块 = CARRIED_CONFIRMED 才允许释放；CARRIED_UNCONFIRMED 保持
抬升不释放、按失败次数原地复拍（上限 STEP_MAX_FAILURES，不以 wall-clock
超时替代）。叠放（``target_kind=block``）：承载方块必须已确认落槽（CONFIRMED
落槽闸），顶面 = 槽底接触基准 + 承载块高度，在携带帧内重新观测（不沿用放置前
旧值）；完整叠放编排归 C2（#1367）。

板跟随裁决消费发布分类（#1373/#1380 W5 终态化 + W6 传播槽消费）：observe_at_current
发布快照携带 finalize 场景分类（``ExplorationSnapshot.classification``），其六槽槽
观测经无容差板先拟合（静态构型档案锚点 + 关系增强终拟合）产出——板动任意大幅都
携带真实观测位置与相对基线板变换，超容差板动不再把缺测槽恒等传播回基线；触发裁决
直消费该分类（无观测帧分类组装），观察链已先于裁决完成该帧的 workspace 提交。
槽侧择主优先发布分类槽实体：直接观测（direct_line/direct_color/block_marker）优先、
传播补全（propagated）次之——目标槽遮挡但有可靠固连锚点时 propagated 槽即放置
目标（遮挡不等于空槽）；分类缺该色（理论不可达）回退观测帧路径。分类板状态矛盾
（inconsistent）/无拟合时 ``_board_recheck_gate`` 判定板状态不可信——安全失败
TRAY_POSE_UNCERTAIN（禁止按不可信板位姿放置，W6 复核闸同口径）。

复检四档（#1333 复检重定义）：槽位预测 = 发布槽实体，块色候选 = 发布块观测
（active_blocks）——档 1 槽位容差内有预期色候选 = CONFIRMED；档 2 看不到块色
候选（推定遮挡）= INDETERMINATE，不撤销关系不播报；档 3 显著偏离 = ANOMALOUS
（步仍成功，关系标异常）；档 4 偏离超滑出口径 = ANOMALOUS + 滑出排除集写入
（档 3/4 的 mark_relation_anomalous/record_slideout_exclusion 属动作后显式维护
接口，issue #1331 §5 保留）。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.height.models import (
    HeightRecordState,
    HeightSourceMode,
    ResolvedBlockHeight,
    StepHeightSnapshot,
)
from embodied_agent.agent.observation.assessment import (
    MATCHED_SLOT_SOURCES,
    SLOT_MATCH_TOLERANCE_M,
    recheck_board_state,
)
from embodied_agent.agent.observation.models import (
    BlockObservation,
    BoardMotionVerdict,
    ExplorationSnapshot,
    RelationState,
    SceneClassification,
    SlotBlockConflict,
)
from embodied_agent.agent.observation.sites import (
    AREA_CANDIDATE_ROLES,
    TARGET_CARRY_ROLE,
    ObservationSiteStore,
)
from embodied_agent.agent.tasks.assembly.entity import confirmed_support_instance
from embodied_agent.agent.tasks.assembly.models import (
    CarriedRecheck,
    CarriedState,
    PickOrigin,
    RecoveryOutcome,
)
from embodied_agent.agent.workspace import (
    STEP_MAX_FAILURES,
    BoardAbortReason,
    BoardFollowAction,
    StepFailureStage,
    StepRecoveryKind,
    WorkspaceObject,
)
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import (
    BlockMeasurement,
    ObservationSite,
    ObservationSnapshot,
    TrayObject,
    TraySlotObservation,
)
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_en, to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
    from embodied_agent.agent.height.service import BlockHeightService
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.config import AppConfig
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.service import VisionService

# 观察位跳过阈值（米）：当前位姿与目标点位距离小于它则已在观察位，跳过 goto
OBS_SKIP_TOLERANCE_M = 0.02

# 携带确认失败次数上限收敛为 STEP_MAX_FAILURES（#1400：单一上限、全阶段共享，
# 收敛自 #1398 携带确认最大尝试次数 3 次口径；消费方见 _observe_while_carrying
# 循环闸与 workspace.STEP_MAX_FAILURES 注释）。

# 复检「滑出」判定距离（米）：块色候选距预测槽位超过它判滑出（槽外），否则判
# 偏离（槽内/近槽错误位置）。未校准，口径 = 槽外/滑出判定距离，#1351 实测后调
_SLIDEOUT_M = 0.15

# 同色槽/物块高度消歧判别下限（#1339 W4 决议七，米）：候选顶面 − 槽底接触高度
# ≥ 本值判物块（显著高于槽底 ≈ 块高 28mm）、< 本值判裸槽/槽线（≈ 黑框印刷面
# 高度 ~0）。取值显著低于块高、显著高于印刷面高度。未校准待 #1351 实测
SLOT_BLOCK_HEIGHT_GATE_M = 0.015

# 恢复位点确认可放/明确掉落的判定距离（#1399，米）：原位/安全释放位容差内出现
# 未确认实体 = 不可放（原位占用 → 下一档安全位；安全位占用 → 试下一候选）；原位
# 容差内出现被携带色块（非持块） = 明确掉落（块已不在吸盘上，不释放）。取值 =
# 槽匹配容差 + 释放/掉落回弹余量。注意该值同时承担「掉落回弹余量」与「占用容忍」
# 两义（#1399 评审 S-P3），实测时分列标定。未校准待 #1351 实测
RECOVERY_SPOT_TOLERANCE_M = 0.05

# 持块候选工具邻域半径（#1399 评审 P2-1，米）：恢复帧在持块状态拍摄，吸盘上的
# 持块会被视觉管线计入 active_blocks——按「与工具相对位置」排除：中心距恢复帧
# 拍照位姿（工具）XY 不超过本值的块判为持块（在工具下方投影），不计入原位/安全
# 位点实体（避免持块使位点恒定「占用」或误判「明确掉落」）。用工具相对位置而非
# instance_id：帧内持块通常关联回 origin.instance_id，但掉落回原位时关联也会复用
# 同一实例，instance_id 无法区分持/落。未校准待 #1351 分列标定
_HELD_TOOL_VICINITY_M = 0.15


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    INDETERMINATE = "indeterminate"
    # 复检异常（偏离/滑出，#1333 复检四档 3/4）：步仍成功，关系标异常
    ANOMALOUS = "anomalous"


class AssemblyStepFailure(Enum):
    """可预期的单步失败，策略由上层任务决定。"""

    TRAY_OCCUPIED = "tray_occupied"
    BLOCK_NOT_FOUND = "block_not_found"
    SOURCE_UNAVAILABLE = "source_unavailable"
    TRAY_NOT_FOUND = "tray_not_found"
    # 板位姿跟随裁决中止（issue #273）：误识别现形 / 位姿不可重建，不放置不毒化
    TRAY_POSE_UNCERTAIN = "tray_pose_uncertain"
    # 逐实例高度测量未确定（issue #1332）：多目质量闸未过/失败次数达上限或
    # MANUAL 档案未填写，不退回单目或历史高度，动作不执行
    HEIGHT_UNRESOLVED = "height_unresolved"
    # 抓取机械动作序列失败（#1398 三态携带语义 PICK_ACTION_FAILED）：pick_block
    # 返回值只代表动作完成，未完成时本步失败收口，不进入目标侧放置链
    PICK_ACTION_FAILED = "pick_action_failed"
    # 叠放目标无法唯一解析（#1340 §六.4）：承载方块未确认落槽或单帧定位不唯一
    TARGET_UNRESOLVED = "target_unresolved"
    # 叠放路径携带状态未确认（#1338 §6）：目标侧照片未确认 CARRIED_CONFIRMED，
    # 保持抬升不释放，按失败次数进入恢复（不以 wall-clock 超时替代）
    CARRIED_UNCONFIRMED = "carried_unconfirmed"
    # 放置机械动作序列失败（终审 Spec P3-1，与 PICK_ACTION_FAILED 同口径）：
    # place_block 返回值只代表动作完成，未完成时不提交关系，按抓取后失败语义
    # 收口进携带失败恢复链（块可能仍持在吸盘上，恢复链观察自证）
    PLACE_ACTION_FAILED = "place_action_failed"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果（失败判定 = failure is not None）。

    复检 ANOMALOUS 时步仍成功（failure=None），anomaly_reason 给出
    deviation（显著偏离）/ slideout（滑出槽外）细分，供任务层播报。
    ``recovery``（#1399/#1335 终审 Spec P2-1）在**抓取成功后**的本步失败收口时
    携带恢复链结果（原位放回/安全释放/明确掉落/未恢复），failure 保持原失败码
    （恢复成功步骤仍失败收口，由任务层按 RecoveryOutcome 处理后续自动流程）。
    """

    task: AssemblyTask
    block_selection: BlockMeasurement | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：BoardAbortReason 枚举成员（issue #390 枚举化）
    abort_reason: BoardAbortReason | None = None
    anomaly_reason: Literal["deviation", "slideout"] | None = None
    recovery: RecoveryOutcome | None = None


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace/log/cancel 五个
    窄依赖 + sites（观察点配置，驱动观察位移动）/explorer（单步采图唯一 I/O
    编排）/follower（板跟随裁决，触发时必接线——None 且触发 = 装配错误显式抛出）
    /heights（高度来源唯一状态拥有者，快照解析与动作换算经其公开接口）/
    height_builder（缺档补测唯一 I/O 编排——本模块不再直接调用多目测量）。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        sites: ObservationSiteStore,
        explorer: ObservationExplorer,
        heights: BlockHeightService,
        height_builder: BlockHeightCatalogBuilder,
        config: AppConfig | None = None,
        follower: BoardPoseFollower | None = None,
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel
        # config 缺省 None = 不下压（旧测试边界；生产恒接线）
        self._config = config
        self._sites = sites
        self._explorer = explorer
        self._heights = heights
        # 缺档补测唯一入口（issue #1340 H5）：多目测量与观察点序列只由 Builder 持有
        self._height_builder = height_builder
        self._follower = follower

    async def execute(
        self,
        task: AssemblyTask,
        *,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> AssemblyStepResult:
        """执行一条装配指令（#1398 新状态机）；不决定播报、继续还是终止。

        session_id 由调用方（任务层）传入，一局一个——单步采帧（源块/目标侧
        持块/复检）经 explorer 计入同一探索会话。height_snapshot 是任务层步首
        冻结的高度快照（#1340 §五.4）：步骤执行中所有高度解析只消费本快照，
        运动中不切换；缺档补测结果只作为本步前置数据，不回写快照。

        顺序：SOURCE_LOCATE → HEIGHT_RESOLVE → PICK → TARGET_CARRY_OBSERVE →
        CARRY_CONFIRM + BOARD_RECHECK/SUPPORT_RECHECK → PLACE →
        RELATION_COMMIT → VERIFY（旧「先拍目标托盘 → 再源区抓块 → 复用旧目标
        坐标放置」流程已随 #1398 退役）。
        """
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        # 步首派生闸（纯工作区派生不采帧）：槽目标维持占用跳过语义（同槽重复放置
        # 是误指令，不是叠放）。**占用闸是误指令跳过、非状态机阶段失败，不累计
        # 失败计数**（#1400「每阶段失败都累计」只针对状态机阶段：源区定位/高度/
        # 抓取/携带/板复核等每次不能安全进入下一阶段的失败）
        if task.target_kind != "block" and self._workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_OCCUPIED)
        support_color = target_color if task.target_kind == "block" else None

        # SOURCE_LOCATE：每步抓取前在源区拍一帧（#1331 单帧定位唯一实例 + 身份
        # 连续性/MOVED 识别），用当前世界系位置和实例关联确认目标方块当前在哪里
        await self._goto_area_obs("source", motion)
        self._cancel.checkpoint()
        located = await self._locate_source_instance(
            block_color, site=self._main_site("source"), session_id=session_id, task=task
        )
        self._cancel.checkpoint()
        if isinstance(located, AssemblyStepResult):
            return located
        instance, frame = located

        # HEIGHT_RESOLVE：身份连续、位置可确认 → 复用开局高度档案（MANUAL=本局
        # 冻结人工块高、MULTIVIEW=当前实例有效多目高度；源区帧发现 MOVED 时档案
        # 仍有效，#1397 同实例 moved/reappeared 保高）；身份中断（ambiguous）或
        # 档案缺失/UNRESOLVED 才触发补测，未过质量闸不得抓取
        block_measurement = await self._resolve_source_measurement(
            instance,
            frame,
            task=task,
            motion=motion,
            session_id=session_id,
            height_snapshot=height_snapshot,
        )
        self._cancel.checkpoint()
        if isinstance(block_measurement, AssemblyStepResult):
            return block_measurement

        # PICK：组装抓取目标并执行抓取动作序列——pick_block 返回值只代表机械动作
        # 序列完成，不等价携带成功（携带状态由目标侧持块观察帧确认）；_pick 同时
        # 冻结抓取原位 PickOrigin（#1399：抓取时刻源区 XY/yaw/支撑平面/拍照位姿/
        # 证据/各 revision，携带失败恢复链消费——哪里拿的放哪里）
        origin = await self._pick(block_measurement, frame=frame, motion=motion)
        self._cancel.checkpoint()
        if origin is None:
            # 抓取动作序列失败：源区定位帧证据透传（机械动作本身无帧证据）
            self._record_step_failure(
                task,
                StepFailureStage.PICK,
                reason="pick_action_failed",
                evidence_ids=frame.evidence_ids,
            )
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.PICK_ACTION_FAILED)

        # TARGET_CARRY_OBSERVE → CARRY_CONFIRM + BOARD_RECHECK/SUPPORT_RECHECK：
        # 携带方块移到独立 target_carry_obs 持块观察位，目标侧单帧同帧确认携带 +
        # 板/承载复核；结果完成前机械臂保持安全持块姿态，禁止下降释放
        rechecked = await self._observe_while_carrying(
            task,
            support_color=support_color,
            motion=motion,
            session_id=session_id,
            height_snapshot=height_snapshot,
        )
        self._cancel.checkpoint()
        if isinstance(rechecked, AssemblyStepResult):
            # 抓取成功后的一切本步失败收口都进入携带失败恢复链（#1335 §八 /
            # 9-05 统一排期决议，终审 Spec P2-1 恢复）：只要无法证明已掉落就必须
            # 先进恢复链——原位优先放回 → 原位不可用则预配置安全释放位；明确掉落
            # 才跳过（恢复链内部自证掉落与否）。恢复结果带 AssemblyStepResult
            # 返回（failure 保留原失败码，任务层按 RecoveryOutcome 处理后续自动
            # 流程；本票不建立任何放置关系）
            return await self._with_recovery(
                rechecked,
                origin,
                block_measurement,
                motion=motion,
                session_id=session_id,
                height_snapshot=height_snapshot,
            )

        # PLACE：入槽/叠放目标（当前帧解析，不沿用旧坐标）；place_block 返回值
        # 与 _pick 同口径（终审 Spec P3-1）：只代表机械动作序列完成，False = 释放
        # 动作未完成——不提交关系，按抓取后失败语义收口进携带失败恢复链（恢复链
        # 观察自证块是否仍在吸盘上）
        if support_color is not None:
            support_measurement = rechecked.target
            assert isinstance(support_measurement, BlockMeasurement)
            place_target = self._vision.build_place_on_block_target(support_measurement, block_measurement)
            # 叠放无槽位补偿路由（承载面是方块顶面，不是托盘槽）
            placed = await motion.place_block(place_target)
        else:
            tray = rechecked.target
            assert isinstance(tray, TrayObject)
            place_target = self._vision.build_place_in_slot_target(tray, block_measurement)
            # tray_key 路由自动补偿层 B（issue #265）；缺省行为与无补偿时完全一致
            placed = await motion.place_block(
                place_target, tray_key=WorkspaceObject.tray(target_color).constellation_key
            )
        self._cancel.checkpoint()
        if not placed:
            # 放置动作序列未完成（不提交关系）：同抓取后失败语义，含 PLACE 阶段
            # 失败计数（#1400 每阶段失败都累计）
            self._record_step_failure(
                task,
                StepFailureStage.PLACE,
                reason="place_block_failed",
                evidence_ids=rechecked.evidence_ids,
            )
            return await self._with_recovery(
                AssemblyStepResult(task=task, failure=AssemblyStepFailure.PLACE_ACTION_FAILED),
                origin,
                block_measurement,
                motion=motion,
                session_id=session_id,
                height_snapshot=height_snapshot,
            )

        # RELATION_COMMIT：实例色登记 + 固连关系（放置释放成功、稳定等待、抬升
        # 无异常后提交；复检异常只标异常不撤销）
        self._workspace.register_instance_color(block_measurement.instance_id, to_en(block_color))
        if support_color is not None:
            # 叠放固连（#1338 §六.4）：被叠方块保留自身 instance_id，建立独立
            # BlockOnBlockRelation；不伪装成 BlockOnSlotRelation，不改变承载方块
            # 的托盘槽固连；叠放异常只标叠放关系
            assert support_measurement.instance_id is not None  # 承载 = 已确认落槽实例
            self._workspace.record_block_on_block(
                top_instance_id=block_measurement.instance_id,
                support_instance_id=support_measurement.instance_id,
                reason="stacking_action",
            )
            assert support_measurement.xy_m is not None
            confirmation, anomaly_reason = await self._confirm_stack_placement(
                block_color,
                target_color=target_color,
                support_xy=support_measurement.xy_m,
                site=self._main_site("target"),
                session_id=session_id,
                motion=motion,
                instance_id=block_measurement.instance_id,
            )
        else:
            # 固连关系建立（issue #1333 grilling 4/7）：单步落槽即写 block_on_slot；
            # 复检异常（ANOMALOUS）只标异常不撤销——仍占槽（目标位不再被后续步骤
            # 触碰），anomalous 不进排除集（位置不可信，写入即毒化「就近已放置排除」）
            assert isinstance(tray, TrayObject)
            slot_key = WorkspaceObject.tray(target_color).constellation_key
            self._workspace.record_block_on_slot(
                instance_id=block_measurement.instance_id,
                slot_id=slot_key,
                reason="placement_action",
            )
            # 放置 = 自身动作产生的已知移动：同步结束该实例旧轨迹（#1331 W4
            # invalidate_instances 设计用途），使下一帧复检走完整观察链时不把
            # 「源区→槽内」判为独立 moved——否则 CONFIRMED 关系被原子提交误标
            # ANOMALOUS，叠放承载前置闸随之失效（联合验收 5+1 场景暴露）。
            # 当前探索会话尚无发布快照（无轨迹）则无需失效——下一帧即会话首帧
            if self._explorer.snapshot(session_id) is not None:
                self._explorer.invalidate_instances(
                    session_id=session_id,
                    instance_ids=(block_measurement.instance_id,),
                    reason="placement_action",
                )
            confirmation, anomaly_reason = await self._confirm_placement(
                block_color,
                target_color,
                site=self._main_site("target"),
                session_id=session_id,
                motion=motion,
                slot_key=slot_key,
                instance_id=block_measurement.instance_id,
            )

        # VERIFY 结论随 AssemblyStepResult 返回（复检不重复执行放置）
        return AssemblyStepResult(
            task=task,
            block_selection=block_measurement,
            confirmation=confirmation,
            failure=None,
            anomaly_reason=anomaly_reason,
        )

    # ─── 单步失败上报（#1400：workspace 失败统计聚合，只上报不自存） ───

    def _record_step_failure(
        self,
        task: AssemblyTask,
        stage: StepFailureStage,
        *,
        reason: str = "",
        evidence_ids: tuple[str, ...] = (),
    ) -> None:
        """阶段失败上报唯一入口（#1400：``update_step_failure`` 原子计数）。

        每次不能安全进入下一阶段（含复拍失败、换点失败、补测失败）都累计
        本步总失败次数；上限判定（``STEP_MAX_FAILURES``）由本模块消费
        （达到上限后跳过本步——携带复核上限后恢复链按 #1399 语义先行）。
        """
        self._workspace.update_step_failure(
            step_seq=task.seq,
            stage=stage,
            reason=reason,
            evidence_ids=evidence_ids,
        )

    def _record_recovery(self, task: AssemblyTask, outcome: RecoveryOutcome) -> None:
        """恢复状态记录（#1400）：只记录恢复结果（kind/cause/证据/轨迹 revision），
        **不建立任何放置关系**（不调 record_block_on_slot/record_block_on_block）。"""
        self._workspace.record_recovery_release(
            step_seq=task.seq,
            kind=StepRecoveryKind(outcome.kind),
            instance_id=outcome.instance_id,
            xy_m=outcome.xy_m,
            z_m=outcome.z_m,
            failure_code=outcome.failure_code,
            cause=outcome.cause,
            evidence_ids=outcome.evidence_ids,
            snapshot_revision=outcome.snapshot_revision,
        )

    async def _with_recovery(
        self,
        failure_result: AssemblyStepResult,
        origin: PickOrigin,
        geometry: BlockMeasurement,
        *,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> AssemblyStepResult:
        """抓取成功后失败收口的统一恢复链入口（#1335 §八 / 9-05 统一排期决议）。

        **抓取成功（pick 成功后）的一切本步失败收口都经本方法回到
        ``_return_or_release_recovery``**——携带复核上限（CARRIED_UNCONFIRMED）、
        板复核 INCONSISTENT（TRAY_POSE_UNCERTAIN）、目标不可解析（
        TRAY_NOT_FOUND/TARGET_UNRESOLVED）、高度未决（HEIGHT_UNRESOLVED）、放置
        动作未完成（PLACE_ACTION_FAILED）一律先恢复再收口：只要无法证明已掉落
        就必须进入恢复链（原位优先放回 → 原位不可用则预配置安全释放位；明确
        掉落才跳过，恢复链内部自证）。恢复结果挂到失败结果上返回（failure 保留
        原失败码），并记录恢复状态——**不建立任何放置关系**（恢复链语义见
        ``_return_or_release_recovery``）。
        """
        recovery = await self._return_or_release_recovery(
            origin,
            geometry,
            motion=motion,
            session_id=session_id,
            height_snapshot=height_snapshot,
        )
        # 恢复状态记录（#1400）：只记录恢复结果，**不建立任何放置关系**
        # （record_block_on_slot/record_block_on_block 一律不调）
        self._record_recovery(failure_result.task, recovery)
        return replace(failure_result, recovery=recovery)

    # ─── 高度链路（issue #1340 H5/#1362） ───

    async def _locate_source_instance(
        self,
        block_color: str,
        *,
        site,
        session_id: str,
        task: AssemblyTask,
    ) -> tuple[BlockObservation, ObservationSnapshot] | AssemblyStepResult:
        """源方块唯一匹配（#1340 §8/#1331 单帧定位）。

        block_area 单帧观察走完整管线，发布快照同色恰一个活动实例才继续
        （#1340 §三.7 实例身份可证明连续）；零候选 = BLOCK_NOT_FOUND、多候选 =
        SOURCE_UNAVAILABLE（#1338 §五.3：同色候选无法唯一关联不随意选取）。
        返回 (实例, 定位帧)。
        """
        with image_stage_scope(self._vision, TaskImageStage("block_locate", color=block_color)):
            snapshot = await self._explorer.observe_at_current(
                site=site, stage="block_locate", session_id=session_id, roles=("block_area",)
            )
        blocks = snapshot.active_blocks(color=to_en(block_color))
        if not blocks:
            self._log("agent", "block_locate_failed", f"{block_color} 块实例零候选")
            self._record_step_failure(
                task,
                StepFailureStage.LOCATE_SOURCE,
                reason="block_not_found",
                evidence_ids=self._observed_frame(snapshot).evidence_ids,
            )
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.BLOCK_NOT_FOUND)
        if len(blocks) > 1:
            self._log("agent", "block_locate_failed", f"{block_color} 块实例不唯一（{len(blocks)} 个候选）")
            self._record_step_failure(
                task,
                StepFailureStage.LOCATE_SOURCE,
                reason="source_unavailable",
                evidence_ids=self._observed_frame(snapshot).evidence_ids,
            )
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.SOURCE_UNAVAILABLE)
        return blocks[0], self._observed_frame(snapshot)

    async def _resolve_source_measurement(
        self,
        instance: BlockObservation,
        frame: ObservationSnapshot,
        *,
        task: AssemblyTask,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> BlockMeasurement | AssemblyStepResult:
        """源方块高度（#1340 §8）：步骤快照冻结来源解析 → 缺档才补测 → 动作换算。

        解析与补测的口径见 ``_resolve_or_ensure``；换算唯一经
        ``bind_to_observation``——自由块支撑面 = 台面接触基准（人工/视觉同式：
        顶面 = 台面基准 + 块自身高度，不保存绝对顶面）。
        """
        resolved = await self._resolve_or_ensure(
            instance, task=task, motion=motion, session_id=session_id, height_snapshot=height_snapshot
        )
        if isinstance(resolved, AssemblyStepResult):
            return resolved
        return self._heights.bind_to_observation(
            resolved=resolved,
            instance=instance,
            frame=frame,
            support_touch_z_m=self._table_touch_z(),
        )

    async def _pick(
        self, block_measurement: BlockMeasurement, *, frame: ObservationSnapshot, motion
    ) -> PickOrigin | None:
        """抓取（PICK 阶段）：组装抓取目标并执行抓取动作序列，冻结抓取原位。

        ``pick_block`` 返回值只代表机械动作序列完成，不等价携带成功——携带状态
        由目标侧持块观察帧确认（#1398 决议）。抓取动作序列成功后把抓取原位冻结
        为不可变 ``PickOrigin``（#1399：抓取时刻源区最新 XY/yaw/支撑平面/拍照
        位姿/快照与平面与高度 revision/证据，携带失败恢复链「哪里拿的放哪里」）；
        机械动作失败返回 None（PICK_ACTION_FAILED，无原位可恢复，不进入目标侧）。
        """
        pick_target = self._vision.build_pick_target(
            block_measurement, press_m=self._config.grip_press_m if self._config is not None else 0.0
        )
        if not bool(await motion.pick_block(pick_target)):
            return None
        return PickOrigin(
            instance_id=block_measurement.instance_id,
            xy_m=block_measurement.xy_m,
            angle_deg=block_measurement.angle_deg if block_measurement.angle_deg is not None else 0.0,
            support_plane="table",
            capture_pose=block_measurement.capture_pose or frame.capture_pose,
            snapshot_revision=frame.snapshot_revision,
            plane_revision=self._vision.plane_revision(),
            height_revision=block_measurement.height_revision,
            evidence_ids=block_measurement.evidence_ids + frame.evidence_ids,
        )

    # ─── 携带失败恢复链（#1399 决议） ───

    async def _return_or_release_recovery(
        self,
        origin: PickOrigin,
        geometry: BlockMeasurement,
        *,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> RecoveryOutcome:
        """携带失败恢复链（#1399 决议）：原位优先放回 → 原位不可用则安全释放位。

        抓取成功后的一切本步失败收口（#1335 §八 / 9-05 统一排期决议，终审 Spec
        P2-1）由 execute 经 ``_with_recovery`` 调用本方法——携带复核上限
        （CARRIED_UNCONFIRMED）、板复核/目标不可解析的各类单次裁决失败均同一
        入口。编排：

        1. 回源区主观察位采恢复观察帧（stage=recovery_check，block_area 角色）；
           位点实体判定前先排除持块候选（``_is_held_candidate``，工具相对位置，
           #1399 评审 P2-1）——恢复帧在持块状态拍摄，吸盘上的持块会进
           active_blocks，不排除会恒定误判位点「占用」或「明确掉落」；
        2. 明确掉落判定：恢复帧在 origin.xy_m 容差
           （``RECOVERY_SPOT_TOLERANCE_M``）内出现被携带色块（非持块） = 块已
           不在吸盘上（掉落回原位置）→ 不释放，实例轨迹失效
           （``explorer.invalidate_instances``，身份连续性失效），步骤失败收口；
        3. 原位放回：origin.xy_m 容差内无任何块实体 = 原位可放 → 经
           ``build_recovery_target``（承载顶面 None、台面基准 + release_clearance，
           保留原抓取方向 yaw）组装恢复目标 → ``motion.return_to_pick_origin``
           释放 → returned_to_origin（保留同一 instance_id 与块高，不建立放置关系）；
        4. 原位占用 → 预配置安全释放位候选（config 有序逐个尝试）：恢复帧确认该
           候选可放——空 = 台面基准；有实体则必须是已确认落槽承载块且顶面可从
           步骤快照解析（顶面 = 槽底存档平面 + 块高，与叠放路径同基准）= 承载
           顶面基准；存在任何未确认实体 = 该候选不可用试下一候选 → 首个可用候选
           释放 → recovery_released（RECOVERY_RELEASED 语义，不调用
           record_block_on_slot/record_block_on_block，不建立任何放置关系）；
        5. 原位占用 + 全部安全位不可用 → not_recovered（failure_code 聚合 +
           ``cause`` 保留最近一次候选释放失败细分，按现有失败语义收口），绝不在
           未知位置释放。

        档案一致性前置闸：抓取后平面/高度档案重标定/重测 = 旧坐标/旧高度作废 →
        not_recovered（不得在未知位置释放）。持有状态口径：明确掉落不释放；其余
        （CONFIRMED/UNCONFIRMED）保守视为持有走原位放回，释放前仍需确认原位可放。
        """
        # 1. 回源区主观察位采恢复观察帧（原位/安全位候选须落在本帧视野内，
        # 配置候选据此摆放）
        await self._goto_area_obs("source", motion)
        self._cancel.checkpoint()
        with image_stage_scope(self._vision, TaskImageStage("recovery_check", block_color=to_zh(geometry.color))):
            snapshot = await self._explorer.observe_at_current(
                site=self._main_site("source"),
                stage="recovery_check",
                session_id=session_id,
                roles=("block_area",),
            )
        self._cancel.checkpoint()
        frame = self._observed_frame(snapshot)
        # 档案一致性前置闸（抓取后重标定/重测 = 旧坐标/旧高度作废）
        if origin.plane_revision != self._vision.plane_revision():
            self._log("agent", "recovery_plane_stale", "平面存档已重标定，旧恢复坐标作废，不释放")
            return RecoveryOutcome(
                kind="not_recovered",
                failure_code="plane_revision_stale",
                instance_id=origin.instance_id,
                evidence_ids=frame.evidence_ids,
                snapshot_revision=frame.snapshot_revision,
            )
        current_height_rev = self._heights.height_revision(session_id=session_id, instance_id=origin.instance_id)
        if current_height_rev is None or current_height_rev != origin.height_revision:
            self._log("agent", "recovery_height_stale", "高度档案已重测/失效，旧高度作废，不释放")
            return RecoveryOutcome(
                kind="not_recovered",
                failure_code="height_revision_stale",
                instance_id=origin.instance_id,
                evidence_ids=frame.evidence_ids,
                snapshot_revision=frame.snapshot_revision,
            )
        carried_en = to_en(geometry.color)
        # 持块候选排除（#1399 评审 P2-1）：恢复帧在持块状态拍摄，吸盘上的持块会
        # 被视觉管线计入 active_blocks——先按「与工具相对位置」排除持块候选，再
        # 判定原位/安全位点实体（避免持块使位点恒定「占用」或误判「明确掉落」）
        spot_blocks = [
            block
            for block in snapshot.active_blocks()
            if block.center_xy_m is not None and not self._is_held_candidate(block, frame=frame)
        ]
        origin_blocks = [
            block for block in spot_blocks if math.dist(block.center_xy_m, origin.xy_m) <= RECOVERY_SPOT_TOLERANCE_M
        ]
        # 2. 明确掉落：原位置出现被携带色块（非持块） = 块已不在吸盘上，不释放
        if any(block.color == carried_en for block in origin_blocks):
            self._log(
                "agent",
                "recovery_dropped",
                f"{to_zh(geometry.color)} 携带块已掉落回原位置（{origin.xy_m}），不释放，实例连续性失效",
            )
            if self._explorer.snapshot(session_id) is not None:
                self._explorer.invalidate_instances(
                    session_id=session_id,
                    instance_ids=(origin.instance_id,),
                    reason="dropped_recovery",
                )
            return RecoveryOutcome(
                kind="dropped",
                instance_id=origin.instance_id,
                evidence_ids=frame.evidence_ids,
                snapshot_revision=frame.snapshot_revision,
            )
        # 3. 原位优先放回（哪里拿的放哪里，保留原抓取方向 yaw）
        if not origin_blocks:
            return await self._release_recovery_target(
                origin,
                geometry,
                xy_m=origin.xy_m,
                angle_deg=origin.angle_deg,
                support_top_z_m=None,
                table_touch_z_m=self._table_touch_z(),
                expected_kind="returned_to_origin",
                motion=motion,
                session_id=session_id,
                frame=frame,
            )
        # 4. 原位占用 → 预配置安全释放位候选（有序逐个尝试）
        self._log("agent", "recovery_origin_occupied", f"原位 {origin.xy_m} 不可放，尝试预配置安全释放位")
        last_cause: str | None = None
        for candidate in self._safe_release_candidates():
            candidate_blocks = [
                block for block in spot_blocks if math.dist(block.center_xy_m, candidate) <= RECOVERY_SPOT_TOLERANCE_M
            ]
            if candidate_blocks:
                # 该处若有实体必须是已确认落槽承载块且顶面可从步骤快照解析；
                # 存在任何未确认实体 = 该候选不可用试下一候选
                support_top_z_m = self._support_top_for_spot(
                    candidate_blocks, snapshot=snapshot, height_snapshot=height_snapshot
                )
                if support_top_z_m is None:
                    self._log(
                        "agent",
                        "recovery_candidate_unavailable",
                        f"安全释放位 {candidate} 存在未确认实体（承载顶面不可解析），试下一候选",
                    )
                    continue
            else:
                support_top_z_m = None  # 该候选当前确认为空 → 台面基准释放
            outcome = await self._release_recovery_target(
                origin,
                geometry,
                xy_m=candidate,
                angle_deg=origin.angle_deg,
                support_top_z_m=support_top_z_m,
                table_touch_z_m=self._table_touch_z(),
                expected_kind="recovery_released",
                motion=motion,
                session_id=session_id,
                frame=frame,
            )
            if outcome.kind != "not_recovered":
                return outcome
            # 保留最近一次候选释放失败的细分根因（#1399 评审 P2-2：全不可用收口
            # 不丢 release_failed/recovery_target_failed 等）
            last_cause = outcome.failure_code
        # 5. 全部安全位不可用（或释放运动失败）→ 按现有失败语义收口
        self._log(
            "agent",
            "recovery_not_recovered",
            f"{to_zh(geometry.color)} 原位与全部安全释放位不可用，保持抬升不释放（不得在未知位置释放）",
        )
        return RecoveryOutcome(
            kind="not_recovered",
            instance_id=origin.instance_id,
            failure_code="no_safe_release_spot",
            cause=last_cause,
            evidence_ids=frame.evidence_ids,
            snapshot_revision=frame.snapshot_revision,
        )

    def _is_held_candidate(self, block: BlockObservation, *, frame: ObservationSnapshot) -> bool:
        """持块候选判定（#1399 评审 P2-1）：恢复帧在持块状态拍摄，吸盘上的持块
        会被视觉管线计入 active_blocks——按「与工具相对位置」识别：中心距恢复帧
        拍照位姿（工具）XY 不超过 ``_HELD_TOOL_VICINITY_M`` 判为持块（在工具下方
        投影），不计入原位/安全位点实体。

        用工具相对位置而非 instance_id：帧内持块通常关联回 origin.instance_id，
        但掉落回原位时关联也会复用同一实例，instance_id 无法区分持/落——工具相对
        位置是几何判别信号（持块在工具下方，掉落块在台面上）。残余边界（工具与
        原位过近、持块投影误差超邻域）留 #1351 实测分列标定。
        """
        tool = frame.capture_pose
        return math.dist(block.center_xy_m, (tool.x, tool.y)) <= _HELD_TOOL_VICINITY_M

    async def _release_recovery_target(
        self,
        origin: PickOrigin,
        geometry: BlockMeasurement,
        *,
        xy_m: tuple[float, float],
        angle_deg: float,
        support_top_z_m: float | None,
        table_touch_z_m: float,
        expected_kind: Literal["returned_to_origin", "recovery_released"],
        motion,
        session_id: str,
        frame: ObservationSnapshot,
    ) -> RecoveryOutcome:
        """组装恢复目标并执行运动释放（#1399）：原位放回与安全释放共用。

        经 ``VisionService.build_recovery_target`` 组装（z = 释放平面 + 块高 +
        release_clearance，携带平面/高度档案 revision 校验）→
        ``motion.return_to_pick_origin`` 回源区观察位 + 移动到目标 XY/yaw/Z +
        place 语义释放。释放成功返回对应 kind 的 RecoveryOutcome（携带目标坐标
        与证据）；组装/运动失败返回 not_recovered（绝不在未知位置释放）。
        """
        try:
            target = self._vision.build_recovery_target(
                geometry,
                x_m=xy_m[0],
                y_m=xy_m[1],
                angle_deg=angle_deg,
                support_top_z_m=support_top_z_m,
                table_touch_z_m=table_touch_z_m,
                release_clearance_m=self._release_clearance(),
                expected_plane_revision=origin.plane_revision,
                expected_height_revision=origin.height_revision,
            )
        except ValueError as exc:
            self._log("agent", "recovery_target_failed", f"恢复目标组装失败: {exc}")
            return RecoveryOutcome(
                kind="not_recovered",
                failure_code="recovery_target_failed",
                instance_id=origin.instance_id,
                evidence_ids=frame.evidence_ids,
                snapshot_revision=frame.snapshot_revision,
            )
        released = await motion.return_to_pick_origin(origin, target)
        self._cancel.checkpoint()
        if not released:
            self._log("agent", "recovery_release_failed", f"恢复释放运动失败（{xy_m}）")
            return RecoveryOutcome(
                kind="not_recovered",
                failure_code="release_failed",
                instance_id=origin.instance_id,
                evidence_ids=frame.evidence_ids,
                snapshot_revision=frame.snapshot_revision,
            )
        self._log(
            "agent",
            "recovery_returned" if expected_kind == "returned_to_origin" else "recovery_released",
            f"{to_zh(geometry.color)} 携带失败恢复："
            f"{'原位放回' if expected_kind == 'returned_to_origin' else '安全释放'} 于 {xy_m}，"
            f"z={target.z * 1000.0:.0f}mm",
        )
        return RecoveryOutcome(
            kind=expected_kind,
            instance_id=origin.instance_id,
            xy_m=xy_m,
            z_m=target.z,
            evidence_ids=frame.evidence_ids,
            snapshot_revision=frame.snapshot_revision,
        )

    def _support_top_for_spot(
        self,
        blocks: list[BlockObservation],
        *,
        snapshot: ExplorationSnapshot,
        height_snapshot: StepHeightSnapshot,
    ) -> float | None:
        """安全释放位承载顶面（#1399 评审 P1/P2-3）：位点容差内**全部实体逐一校验**
        ——任一未确认实体 = 该候选不可用（None，试下一候选）；全部确认时按确认实例
        解析顶面接触高度（释放平面 = 承载顶面 + release_clearance）。

        身份口径与叠放承载同源：观测块先按其 CONFIRMED 槽固连实例判定「已确认
        放置/落槽」——observed_id 命中直接采用；否则按颜色唯一已确认实例统一定位
        （与 ``_reobserve_carried_target`` 的 ID 统一定位同手法，同一物理块不得
        双身份）。多实体身份不一致（同一位点出现不同确认实例）= 位点不可用。
        顶面 = 该确认实例从步骤快照解析的高度——**支撑基准 = 槽底存档平面**
        （``_slot_floor_touch_z``，已确认落槽承载块顶面 = 槽底接触高度 + 块高，
        与叠放路径同基准；不再误用台面基准）；只消费快照（``resolve_height``），
        不触发多目补测（恢复链不引入携带态多目运动，顶面不可解析即保守弃用）。
        """
        identities: list[tuple[BlockObservation, str]] = []
        for block in blocks:
            relation = self._workspace.relation_for_block(block.instance_id)
            if relation is not None and relation.state is RelationState.CONFIRMED:
                identity_id = block.instance_id
            else:
                confirmed_id = confirmed_support_instance(to_zh(block.color), workspace=self._workspace)
                if confirmed_id is None:
                    return None  # 存在未确认实体 → 候选不可用
                identity_id = confirmed_id
            identities.append((block, identity_id))
        if len({identity_id for _block, identity_id in identities}) != 1:
            return None  # 多实体身份不一致 → 位点不可用
        identity = replace(identities[0][0], instance_id=identities[0][1])
        try:
            resolved = self._heights.resolve_height(instance=identity, step_snapshot=height_snapshot)
        except ValueError:
            return None  # 顶面未知 → 候选不可用
        measurement = self._heights.bind_to_observation(
            resolved=resolved,
            instance=identity,
            frame=self._observed_frame(snapshot),
            support_touch_z_m=self._slot_floor_touch_z(),
        )
        return measurement.top_contact_z_m

    def _safe_release_candidates(self) -> tuple[tuple[float, float], ...]:
        """预配置安全释放位候选（#1399，config 有序逐个尝试；不得使用承载方块 XY）。

        畸形配置（内层非 [x, y] 二元组）显式拒绝——pydantic 只保证类型不保证长度，
        不 raw IndexError 兜底（#1399 评审 S-P3）。
        """
        if self._config is None:
            return ()
        candidates: list[tuple[float, float]] = []
        for value in self._config.recovery_safe_release_xy_m:
            if not isinstance(value, (list, tuple)) or len(value) < 2:
                raise ValueError(f"安全释放位候选配置非法（需 [x, y] 二元组）: {value!r}")
            candidates.append((float(value[0]), float(value[1])))
        return tuple(candidates)

    def _release_clearance(self) -> float:
        """恢复释放安全余量（#1399，config 热读；缺省 0.0 与旧行为一致）。"""
        return self._config.release_clearance_m if self._config is not None else 0.0

    async def _observe_while_carrying(
        self,
        task: AssemblyTask,
        *,
        support_color: str | None,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> CarriedRecheck | AssemblyStepResult:
        """目标侧持块观察（#1398 新状态机 TARGET_CARRY_OBSERVE → CARRY_CONFIRM +
        BOARD_RECHECK/SUPPORT_RECHECK）。

        抓取抬升后把携带方块移到独立 ``target_carry_obs`` 持块观察位（不默认复用
        空载 target_area_obs；可配置多候选）；到位只拍一帧，同帧确认携带方块与
        板/承载方块（正常路径不默认双拍）。目标侧图像处理期间机械臂保持安全持块
        姿态，结果完成前禁止下降释放。

        携带未确认（当前点遮挡/质量不足）按失败次数切换到下一候选持块观察点重新
        单帧复核（#1335 §五.4：换点后从新点重检、失败计数继续累计到本步总次数
        ``STEP_MAX_FAILURES``，#1400 收敛自 CARRIED_CONFIRM_MAX_TRIES 口径）；候选点
        经取模循环——候选不足时自然回落到同点原地复拍（§二.5）。当前点未示教/
        不可达同样按失败次数换点。目标不可解释（板状态矛盾/承载未落槽/候选不唯一）
        ＝安全失败，不消费旧坐标放置——由 execute 收口统一进携带失败恢复链
        （#1335 §八 / 9-05 统一排期决议）。
        """
        carry_sites = self._sites.sites_for(TARGET_CARRY_ROLE)
        if not carry_sites:
            raise RuntimeError("目标侧持块观察位未配置（生产配置恒存在，显式错误不兜底）")
        site_index = 0
        # 失败次数循环闸（#1400）：本步总失败次数 < 上限时继续复拍/换点；每次
        # 未确认/换点失败都经 update_step_failure 累计（全阶段共享单一计数，
        # 收敛自 #1398 CARRIED_CONFIRM_MAX_TRIES 口径），到达上限不再重试
        while self._workspace.step_failure_count(task.seq) < STEP_MAX_FAILURES:
            site = carry_sites[site_index]
            moved = await self._goto_carry_obs(site, motion)
            self._cancel.checkpoint()
            if not moved:
                # 当前点不可达（未示教/不可达）：按失败次数换下一候选持块观察点
                self._record_step_failure(task, StepFailureStage.CARRY_CONFIRM, reason="carry_site_unreachable")
                site_index = (site_index + 1) % len(carry_sites)
                continue
            outcome = await self._reobserve_carried_target(
                task,
                target_color=to_zh(task.target_color),
                support_color=support_color,
                site=site,
                session_id=session_id,
                motion=motion,
                height_snapshot=height_snapshot,
            )
            self._cancel.checkpoint()
            if isinstance(outcome, AssemblyStepResult):
                return outcome
            if outcome.carried is CarriedState.CONFIRMED:
                return outcome
            # 携带未确认（当前点遮挡/质量不足）：保持抬升不释放；按失败次数换下一
            # 候选持块观察点重新单帧复核（#1335 §五.4），失败计数继续累计
            self._record_step_failure(
                task,
                StepFailureStage.CARRY_CONFIRM,
                reason="carried_unconfirmed",
                evidence_ids=outcome.evidence_ids,
            )
            self._log(
                "agent",
                "carried_unconfirmed",
                f"{to_zh(task.block_color)} 携带状态第 {self._workspace.step_failure_count(task.seq)} 次复核未确认，"
                f"保持抬升不释放，换候选持块观察点 {site.site_id}",
            )
            site_index = (site_index + 1) % len(carry_sites)
        return AssemblyStepResult(task=task, failure=AssemblyStepFailure.CARRIED_UNCONFIRMED)

    async def _goto_carry_obs(self, site: ObservationSite, motion) -> bool:
        """移动到持块观察点；当前已在该点位（位置容差内）则跳过运动（换点/复拍
        复检时同点再采）。

        未示教/不可达返回 False（调用方按失败次数换候选持块观察点）；不回退空载
        观察位。站位跳过判定复用 ``_goto_obs`` 单一实现。
        """
        return await self._goto_obs(site.waypoint, lambda: motion.move_to_target_carry_observation(site.waypoint))

    async def _reobserve_carried_target(
        self,
        task: AssemblyTask,
        *,
        target_color: str,
        support_color: str | None,
        site,
        session_id: str,
        motion,
        height_snapshot: StepHeightSnapshot,
    ) -> CarriedRecheck | AssemblyStepResult:
        """携带中目标侧单帧复核（#1398 新状态机 CARRY_CONFIRM + BOARD_RECHECK/
        SUPPORT_RECHECK）：调用方已把臂带到目标侧持块观察位，本方法在该位置单帧
        复核托盘/承载实体位置、板状态与携带状态——只判位置，不重测抓取块高度。

        托盘目标复走槽侧链路（择主 + 触发裁决 + 消歧，stage=carried_recheck）
        刷新放置托盘；叠放承载目标（``support_color`` 非 None）在当前携带帧重新
        观测已确认落槽的承载方块顶面——CONFIRMED 落槽闸 + 步骤快照高度，顶面 =
        槽底接触基准 + 承载块高度，不沿用放置前旧值（#1398 决议 8）。两条路径
        都据目标侧照片确认携带状态（#1338 §6 通用条款：可见被携带块 =
        CARRIED_CONFIRMED，不可见 = CARRIED_UNCONFIRMED——保持抬升不释放）。
        返回刷新后的放置目标（``CarriedRecheck.target``）；目标不可解释 = 安全
        失败，不消费旧坐标放置。
        """
        if support_color is not None:
            # 叠放承载（#1340 §一/§六.4 逻辑并入携带帧）：承载方块必须已确认落槽
            # （CONFIRMED，#1338 §六.1——ANOMALOUS 位置不可信不得作承载面）
            confirmed_id = confirmed_support_instance(support_color, workspace=self._workspace)
            if confirmed_id is None:
                self._log("agent", "support_not_placed", f"{support_color} 承载方块未确认落槽，不叠放")
                self._record_step_failure(task, StepFailureStage.BOARD_RECHECK, reason="support_not_placed")
                return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TARGET_UNRESOLVED)
            snapshot = await self._explorer.observe_at_current(
                site=site, stage="carried_recheck", session_id=session_id, roles=("tray_area",)
            )
            # 承载复核同样过板状态三态复核闸：板状态不可信时承载位置不可信——不
            # 叠放（TARGET_UNRESOLVED，保持抬升不释放、不消费旧坐标）
            gate = self._board_recheck_gate(snapshot, task=task)
            if isinstance(gate, AssemblyStepResult):
                self._log(
                    "agent", "carried_recheck_failed", f"承载 {support_color} 位置不可信（板状态复核未过），不放置"
                )
                return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TARGET_UNRESOLVED)
            candidates = [
                block for block in snapshot.active_blocks(color=to_en(support_color)) if block.center_xy_m is not None
            ]
            if len(candidates) != 1:
                self._log(
                    "agent",
                    "carried_recheck_failed",
                    f"承载 {support_color} 位置不可解释（{len(candidates)} 候选）",
                )
                self._record_step_failure(
                    task,
                    StepFailureStage.BOARD_RECHECK,
                    reason=f"support_candidates:{len(candidates)}",
                    evidence_ids=self._observed_frame(snapshot).evidence_ids,
                )
                return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TARGET_UNRESOLVED)
            support = candidates[0]
            # 承载身份统一定位提前到高度解析前（#1331 评论[1] §6「返回身份必须由
            # Explorer 当前实例传入」）：放置动作使承载块旧轨迹失效，重观测携带新
            # 观测 ID——同色唯一候选 + 已确认落槽即同一物理块。在 ``_resolve_or_ensure``
            # 前把观测身份统一回 CONFIRMED 关系 ID，使高度解析/建档/消费记录/关系
            # 三处 key 全部落在 confirmed_id（同一物理块不得双身份）
            if support.instance_id != confirmed_id:
                support = replace(support, instance_id=confirmed_id)
            # 边界注记（#1398 评审 P3-3）：``_resolve_or_ensure`` 在 MULTIVIEW 缺档时
            # 经 Builder ``ensure_instance`` 触发多目运动——此时臂已持块（携带态测高）。
            # 旧顺序该调用发生在抓取前（空载）；开局建档覆盖全色时生产基本不触发，
            # #1339 W4 决议七已允许携带态顶面探测；携带态多目运动的机械安全由
            # #1351 实测确认
            resolved = await self._resolve_or_ensure(
                support, task=task, motion=motion, session_id=session_id, height_snapshot=height_snapshot
            )
            if isinstance(resolved, AssemblyStepResult):
                return resolved
            support_measurement = self._heights.bind_to_observation(
                resolved=resolved,
                instance=support,
                frame=self._observed_frame(snapshot),
                support_touch_z_m=self._slot_floor_touch_z(),
            )
            # 携带状态：目标侧照片可见被携带块（block_color）→ 确认仍被携带；
            # 不可见（滑落/遮挡）→ UNCONFIRMED，保持抬升不释放
            carried_visible = bool(snapshot.active_blocks(color=to_en(task.block_color)))
            carried = CarriedState.CONFIRMED if carried_visible else CarriedState.UNCONFIRMED
            return CarriedRecheck(
                target=support_measurement,
                carried=carried,
                evidence_ids=self._observed_frame(snapshot).evidence_ids,
            )
        return await self._locate_tray(
            target_color,
            site=site,
            session_id=session_id,
            task=task,
            motion=motion,
            stage="carried_recheck",
            carried_block_color=task.block_color,
        )

    async def _resolve_or_ensure(
        self,
        instance: BlockObservation,
        *,
        task: AssemblyTask,
        motion,
        session_id: str,
        height_snapshot: StepHeightSnapshot,
    ) -> ResolvedBlockHeight | AssemblyStepResult:
        """高度来源闸（#1340 §三.7/§8）：步骤快照解析 → 缺档处置。

        快照命中（同实例 VALID 视觉记录或已填人工值）直接返回——步级冻结，
        运动中不切换；MANUAL 命中时经 service ``record_manual_consumption``
        登记逐实例消费（任务报告口径，MANUAL 无视觉记录）。缺档时 MANUAL
        明确失败（人工值不静默回退视觉）、MULTIVIEW 调 Builder
        ``ensure_instance`` 补测，补测结果（新测量 revision）直接作为本步
        前置数据消费，不回写步骤快照。补测失败 = HEIGHT_UNRESOLVED
        （不退回单目/样例/历史高度）。
        """
        try:
            resolved = self._heights.resolve_height(instance=instance, step_snapshot=height_snapshot)
        except ValueError:
            pass  # 缺档：快照无该实例有效来源，或 MANUAL 档案未填该色——下方按模式处置
        else:
            if resolved.source is HeightSourceMode.MANUAL:
                # MANUAL 态每实例消费登记（报告口径 #1362 P2 修复）：人工值解析
                # 即消费，任务报告按实例记录最终来源与人工配置 revision
                self._heights.record_manual_consumption(session_id=session_id, resolved=resolved)
            return resolved
        if height_snapshot.mode is HeightSourceMode.MANUAL:
            self._log("agent", "height_manual_missing", f"{instance.color} 人工高度未填写，MANUAL 模式无兜底")
            self._record_step_failure(task, StepFailureStage.HEIGHT_RESOLVE, reason="manual_height_missing")
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)
        try:
            record = await self._height_builder.ensure_instance(
                session_id=session_id, instance_id=instance.instance_id, motion=motion
            )
        except (ValueError, RuntimeError) as exc:
            self._log("agent", "height_ensure_failed", f"{instance.instance_id} 补测失败: {exc}")
            self._record_step_failure(task, StepFailureStage.HEIGHT_RESOLVE, reason=f"ensure_failed:{exc}")
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)
        if record.state is not HeightRecordState.VALID or record.height_m is None:
            self._log("agent", "height_unresolved", f"{instance.instance_id} 补测仍未过质量闸（{record.state.value}）")
            self._record_step_failure(
                task,
                StepFailureStage.HEIGHT_RESOLVE,
                reason=f"remeasure_{record.state.value}",
                evidence_ids=record.evidence_ids,
            )
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.HEIGHT_UNRESOLVED)
        return ResolvedBlockHeight(
            instance_id=record.instance_id,
            color=record.color,
            height_m=record.height_m,
            source=HeightSourceMode.MULTIVIEW,
            source_revision=record.measurement_revision,
            evidence_ids=record.evidence_ids,
        )

    def _table_touch_z(self) -> float:
        """台面接触基准（#1340 §二）：平面存档缺失显式报错（不变量守卫）。"""
        z = self._vision.table_plane_touch_z()
        if z is None:
            raise RuntimeError("台面接触高度未存档（平面未标定在采帧时即抛 PlaneNotCalibratedError，此处为不变量守卫）")
        return z

    def _slot_floor_touch_z(self) -> float:
        """槽底接触基准（#1340 §二）：平面存档缺失显式报错（不变量守卫）。"""
        z = self._vision.slot_floor_touch_z()
        if z is None:
            raise RuntimeError(
                "槽底接触高度未存档（槽底平面未标定在采帧时即抛 PlaneNotCalibratedError，此处为不变量守卫）"
            )
        return z

    # ─── 槽侧链路 ───

    def _board_recheck_gate(
        self,
        snapshot: ExplorationSnapshot,
        *,
        task: AssemblyTask,
    ) -> AssemblyStepResult | None:
        """发布快照板状态三态复核闸（#1380/#1373，W6 放置前单点判定）。

        消费发布分类（``ExplorationSnapshot.classification``）经
        ``assessment.recheck_board_state`` 三态复核——与本模块旧 inconsistent 单刀
        检查合并为单点判定（消除两套闸判断）：

        - INCONSISTENT（证据矛盾/无拟合，板状态不可信）→ 返回
          TRAY_POSE_UNCERTAIN（abort=UNRECONSTRUCTABLE）：矛盾帧不消费任何坐标；
          唯一消费方 = 目标侧携带帧（#1398 起），保持抬升不释放、不进入携带重试
          循环（由 execute 收口统一进携带失败恢复链，见 ``_with_recovery``）；
          承载路径调用方按 TARGET_UNRESOLVED 收口；
        - MOVED → 板事件已在观察管线内原子提交（W5 链路），目标经发布槽实体取
          天然新位置，返回 None 放行；
        - UNCHANGED → 复用目标，返回 None。

        classification 为 None = explorer 版本不匹配，显式 RuntimeError（W5 已定
        守卫，同一口径，不兜底）。
        """
        classification = snapshot.classification
        if classification is None:
            raise RuntimeError("发布快照未携带场景分类（explorer 版本不匹配）")
        verdict = recheck_board_state(classification)
        if verdict.verdict is BoardMotionVerdict.INCONSISTENT:
            self._log(
                "agent",
                "board_recheck_inconsistent",
                f"目标侧板状态复核矛盾（{verdict.reason}），保持抬升不释放",
            )
            self._record_step_failure(
                task,
                StepFailureStage.BOARD_RECHECK,
                reason=f"board_inconsistent:{verdict.reason}",
                evidence_ids=self._observed_frame(snapshot).evidence_ids,
            )
            return AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                abort_reason=BoardAbortReason.UNRECONSTRUCTABLE,
            )
        if verdict.verdict is BoardMotionVerdict.MOVED:
            self._log("agent", "board_recheck_moved", "板移动已提交，目标按新基线重算")
            return None
        self._log("agent", "board_recheck_unchanged", "板相对基线无显著移动，复用目标")
        return None

    async def _locate_tray(
        self,
        target_color: str,
        *,
        site,
        session_id: str,
        task: AssemblyTask,
        motion,
        stage: str = "carried_recheck",
        carried_block_color: str | None = None,
    ) -> TrayObject | CarriedRecheck | AssemblyStepResult:
        """槽侧链路（#1331 W6 + #1373/#1380 W5，#1398 起只消费目标侧携带帧）：
        单帧观察 → 板状态门 → 同色择主 → 触发裁决。

        经 ``explorer.observe_at_current`` 走完整观察管线（采帧 → 归类 → 关联 →
        workspace 帧级原子提交 → 发布快照），workspace 状态提交只经观察链；本方法
        只消费发布快照——发布分类经 ``_board_recheck_gate`` 三态复核闸（W6 单点
        判定）后，同色择主/触发信号取发布分类槽实体（``ExplorationSnapshot.
        classification``，六槽完整 + 无容差板先拟合的真实观测位置：直接观测优先、
        传播补全次之，不再组装观测帧分类），板跟随裁决直消费发布分类。返回目标
        TrayObject；无可行托盘/裁决中止返回携带失败码的 AssemblyStepResult。
        旧抓取前定位（tray_locate）路径已随 #1398 退役——目标侧只采携带帧单帧
        （stage=carried_recheck）。

        板状态三态（``_board_recheck_gate``）：UNCHANGED 复用目标；MOVED 板事件已
        在观察链原子提交、目标按发布槽新位置重算放行；INCONSISTENT（矛盾/无拟合）
        安全失败 TRAY_POSE_UNCERTAIN（abort=UNRECONSTRUCTABLE），不消费旧坐标
        （旧的 inconsistent 单刀检查已合并入该闸，#1380）。

        ``carried_block_color`` 提供时（携带复核）在同一目标侧帧上确认携带状态
        （#1338 §6 通用条款：可见被携带块 = CARRIED_CONFIRMED，不可见 =
        CARRIED_UNCONFIRMED），返回 ``CarriedRecheck`` 包装刷新后的托盘。

        无先验且同色候选不唯一 = 目标不唯一、无可行托盘裁决（#1331 §6）：返回
        TRAY_POSE_UNCERTAIN（abort_reason=NO_PRIOR），不再取首个候选兜底。

        #1339 W4 决议七：发布分类携带目标色 ``SlotBlockConflict``（同色槽/物块
        单帧无法唯一解释）时，先经多目高度消歧（``_resolve_slot_block_conflict``）
        定槽观测——择主/触发裁决/携带复核全部在消歧后的槽候选上继续；消歧未决
        （探测失败或高度同判）= 安全失败 TRAY_POSE_UNCERTAIN（未释放前失败，
        不释放不消费旧坐标）。
        """
        snapshot = await self._explorer.observe_at_current(
            site=site, stage=stage, session_id=session_id, roles=("tray_area",)
        )
        frame = self._observed_frame(snapshot)
        # 板状态三态复核闸（W6 单点判定，消除旧的 inconsistent 单刀检查）：
        # UNCHANGED/MOVED 放行（MOVED 板事件已在观察链原子提交，目标取发布槽新
        # 位置）；INCONSISTENT 安全失败不消费旧坐标（携带复核 = 保持抬升不释放）
        gate = self._board_recheck_gate(snapshot, task=task)
        if isinstance(gate, AssemblyStepResult):
            return gate
        classification = snapshot.classification
        assert classification is not None  # gate 已守卫（缺分类显式 RuntimeError）
        # #1339 W4 决议七：目标色同色槽/块候选冲突（单帧无法唯一解释）→ 目标侧、
        # 未释放前多目顶面探测（携带复核入口，探测只在冲突候选上、只解决当前候选
        # 身份）；消歧成功 = 择主取判为裸槽的候选位置
        target_conflicts = [conflict for conflict in classification.conflicts if conflict.color == to_en(target_color)]
        if target_conflicts:
            resolved = await self._resolve_slot_block_conflict(
                target_conflicts[0],
                frame=frame,
                classification=classification,
                task=task,
                session_id=session_id,
                motion=motion,
            )
            self._cancel.checkpoint()
            if isinstance(resolved, AssemblyStepResult):
                return resolved
            same_color = [resolved]
        else:
            # 择主优先发布分类槽实体（W5 无容差板先拟合六槽完整模型）：直接观测
            # （direct_line/direct_color/block_marker）优先、传播补全（propagated）
            # 次之——目标槽遮挡但有可靠固连锚点时 propagated 槽即放置目标（遮挡
            # 不等于空槽）；分类缺该色（理论不可达：六槽完整）回退观测帧路径
            color_en = to_en(target_color)
            classified_slots = [slot for slot in classification.slots if slot.color == color_en]
            if classified_slots:
                # 直接观测来源 = assessment 权威集合（MATCHED_SLOT_SOURCES：
                # direct_line/direct_color/block_marker），不重复字面量语义
                direct_only = [slot for slot in classified_slots if slot.source in MATCHED_SLOT_SOURCES]
                same_color = direct_only if direct_only else list(classified_slots)
            else:
                same_color = [slot for slot in frame.tray_slots if slot.color == color_en]
        if not same_color:
            self._record_step_failure(
                task,
                StepFailureStage.BOARD_RECHECK,
                reason="tray_not_found",
                evidence_ids=frame.evidence_ids,
            )
            return AssemblyStepResult(task=task, failure=AssemblyStepFailure.TRAY_NOT_FOUND)
        priors = self._workspace.prior_positions(WorkspaceObject.tray(target_color))
        if priors:
            primary = min(same_color, key=lambda slot: math.dist(slot.center_xy_m, priors[0]))
        elif len(same_color) > 1:
            # 无先验且同色候选不唯一：无可行托盘裁决（不再取首个兜底，issue #1331 §6）
            self._record_step_failure(
                task,
                StepFailureStage.BOARD_RECHECK,
                reason="no_prior_ambiguous",
                evidence_ids=frame.evidence_ids,
            )
            return AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                abort_reason=BoardAbortReason.NO_PRIOR,
            )
        else:
            primary = same_color[0]
        trigger = self._workspace.follow_trigger(
            target_color,
            primary.center_xy_m,
            primary.frame_angle_deg,
            available_count=len(same_color),
        )
        if trigger is None:
            tray = self._tray_object(primary, frame, target_color)
        else:
            follower = self._follower
            if follower is None:
                raise RuntimeError("板跟随触发但未接线 BoardPoseFollower（生产恒接线）")
            adjudication = await follower.resolve_from_classification(
                target_color=target_color,
                classification=classification,
            )
            if adjudication.action is BoardFollowAction.ABORT:
                self._record_step_failure(
                    task,
                    StepFailureStage.BOARD_RECHECK,
                    reason=f"adjudication_abort:{adjudication.reason.value}",
                    evidence_ids=frame.evidence_ids,
                )
                return AssemblyStepResult(
                    task=task,
                    failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                    abort_reason=adjudication.reason,
                )
            assert adjudication.tray is not None  # FOLLOW 裁决必有目标托盘
            tray = self._tray_at_floor_z(adjudication.tray)
        if carried_block_color is not None:
            # 携带状态（#1338 §6）：同一目标侧帧可见被携带块 → 确认仍被携带；
            # 不可见（滑落/遮挡）→ UNCONFIRMED，保持抬升不释放
            carried_visible = bool(snapshot.active_blocks(color=to_en(carried_block_color)))
            return CarriedRecheck(
                target=tray,
                carried=CarriedState.CONFIRMED if carried_visible else CarriedState.UNCONFIRMED,
                evidence_ids=frame.evidence_ids,
            )
        return tray

    async def _resolve_slot_block_conflict(
        self,
        conflict: SlotBlockConflict,
        *,
        frame: ObservationSnapshot,
        classification: SceneClassification,
        task: AssemblyTask,
        session_id: str,
        motion,
    ) -> TraySlotObservation | AssemblyStepResult:
        """同色槽/物块冲突多目高度消歧（#1339 W4 决议七）：目标侧、未释放前。

        对冲突两候选逐个 ``height_builder.probe_candidate_top`` 顶面探测（一次性
        判别测量：不写高度服务记录、不建档案、不计补测/重建数——探测结果只影响
        本步择主，不覆盖稳定高度档案）。判别：顶面 − 槽底接触高度 ≥
        ``SLOT_BLOCK_HEIGHT_GATE_M`` → 物块候选，< 下限 → 裸槽候选。恰一物块
        一裸槽 → 返回裸槽候选作槽观测（另一物块候选照常独立，登记归后续观察链）；
        探测失败或同判（高度相同/不确定度重叠）→ 消歧未决不强行分类，安全失败
        TRAY_POSE_UNCERTAIN（abort_reason=MISIDENTIFICATION）——不释放不消费
        旧坐标。
        """
        self._cancel.checkpoint()
        candidates = self._conflict_candidates(frame, conflict, classification)
        if len(candidates) != 2:
            self._log(
                "agent",
                "slot_block_disambiguation_failed",
                f"{conflict.color} 冲突候选在观测帧中无法唯一定位（{len(candidates)} 个）",
            )
            self._record_step_failure(
                task,
                StepFailureStage.BOARD_RECHECK,
                reason="disambiguation_candidates_unresolved",
                evidence_ids=frame.evidence_ids,
            )
            return AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                abort_reason=BoardAbortReason.MISIDENTIFICATION,
            )
        slot_floor_z = self._slot_floor_touch_z()
        interpretations: list[tuple[TraySlotObservation, bool | None]] = []
        for candidate in candidates:
            measurement = await self._height_builder.probe_candidate_top(
                session_id=session_id,
                color=candidate.color,
                center_xy_m=candidate.center_xy_m,
                motion=motion,
            )
            self._cancel.checkpoint()
            if measurement is None:
                interpretations.append((candidate, None))
            else:
                interpretations.append(
                    (candidate, measurement.top_contact_z_m - slot_floor_z >= SLOT_BLOCK_HEIGHT_GATE_M)
                )
        bare = [candidate for candidate, is_block in interpretations if is_block is False]
        blocky = [candidate for candidate, is_block in interpretations if is_block is True]
        if len(bare) == 1 and len(blocky) == 1:
            self._log(
                "agent",
                "slot_block_disambiguated",
                f"{conflict.color} 槽/块高度消歧完成：槽候选取顶面≈槽底（{len(bare)} 个），"
                f"块候选顶面显著更高（{len(blocky)} 个）",
            )
            return bare[0]
        self._log(
            "agent",
            "slot_block_disambiguation_failed",
            f"{conflict.color} 槽/块高度消歧未决（探测失败或高度同判，不确定度重叠）",
        )
        self._record_step_failure(
            task,
            StepFailureStage.BOARD_RECHECK,
            reason="disambiguation_unresolved",
            evidence_ids=frame.evidence_ids,
        )
        return AssemblyStepResult(
            task=task,
            failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
            abort_reason=BoardAbortReason.MISIDENTIFICATION,
        )

    def _conflict_candidates(
        self,
        frame: ObservationSnapshot,
        conflict: SlotBlockConflict,
        classification: SceneClassification,
    ) -> tuple[TraySlotObservation, ...]:
        """冲突候选 → 观测帧世界候选（回链反查；回链不可用时按同色 + 冲突槽预测
        位容差回退——生产手造帧/像素回链缺失场景）。

        冲突的 candidate_ids 是像素候选回链（``fuse_tray_slots`` 保序，托盘点
        ``color_candidates`` 与 ``tray_slots`` 索引一一对应）；回链全部命中才用，
        部分命中/全空走回退：同色候选且落在冲突槽预测位（分类六槽观测）容差内。
        """
        by_pixel_id: dict[str, TraySlotObservation] = {}
        for index, obs in enumerate(frame.tray_slots):
            if index < len(frame.color_candidates):
                candidate_id = frame.color_candidates[index].candidate_id
                if candidate_id is not None:
                    by_pixel_id[candidate_id] = obs
        resolved = tuple(by_pixel_id[pid] for pid in conflict.candidate_ids if pid in by_pixel_id)
        if len(resolved) == len(conflict.candidate_ids) and len(resolved) == 2:
            return resolved
        slot_prediction = next((slot for slot in classification.slots if slot.slot_id == conflict.slot_id), None)
        if slot_prediction is None:
            return ()
        return tuple(
            obs
            for obs in frame.tray_slots
            if obs.color == conflict.color
            and math.dist(obs.center_xy_m, slot_prediction.center_xy_m) <= SLOT_MATCH_TOLERANCE_M
        )

    async def _confirm_placement(
        self,
        block_color: str,
        target_color: str,
        *,
        site,
        session_id: str,
        motion,
        slot_key: str,
        instance_id: str,
    ) -> tuple[PlacementConfirmation, Literal["deviation", "slideout"] | None]:
        """复检四档（#1333 复检重定义；同色不可判定走旧捷径不采帧）。

        档 1 槽位容差内有预期色候选 → CONFIRMED；档 2 看不到块色候选（推定
        遮挡）→ INDETERMINATE，不撤销关系不播报；档 3/4 显著偏离/滑出 →
        ANOMALOUS（步仍成功，调用方 failure=None），关系标异常，滑出档另写
        排除集。返回 (确认结论, 异常细分)。

        单帧板状态检查（#1331 W6）：经 ``observe_at_current`` 走完整观察管线并只
        消费发布快照——槽位预测 = 发布槽实体、块色候选 = 发布块观测，不触发方块
        高度双目重测（块测量只发生在开局建档与抓取前缺档补测，本复检不复测）。
        判定逻辑与叠放复检共用 ``_recheck_placement``（入/叠放同口径）。
        """
        if block_color == target_color:
            return PlacementConfirmation.INDETERMINATE, None

        def resolve_slot_predict(snapshot: ExplorationSnapshot) -> tuple[float, float]:
            # 槽位预测 = 发布分类槽实体（六槽完整；缺失 = 调用序破坏，显式报错不兜底）
            predicted = next((slot for slot in snapshot.entities_for("tray_area") if slot.slot_id == slot_key), None)
            if predicted is None:
                raise RuntimeError(
                    f"场景归类缺失槽 {slot_key}（应六槽完整；托盘基线未建立或已损坏，"
                    "单步执行前必须完成 explorer bootstrap）"
                )
            return predicted.center_xy_m

        return await self._recheck_placement(
            block_color,
            target_color=target_color,
            site=site,
            session_id=session_id,
            motion=motion,
            resolve_predict=resolve_slot_predict,
            mark_anomalous=lambda reason: self._workspace.mark_relation_anomalous(
                instance_id=instance_id, reason=reason
            ),
            write_slideout_exclusion=True,
            log_action="placement_anomaly",
            log_verb="复检异常",
            distance_desc=f"距{target_color}预测槽位",
        )

    async def _confirm_stack_placement(
        self,
        block_color: str,
        *,
        target_color: str,
        support_xy: tuple[float, float],
        site,
        session_id: str,
        motion,
        instance_id: str,
    ) -> tuple[PlacementConfirmation, Literal["deviation", "slideout"] | None]:
        """叠放复检（#1338 §六.4/§六.5）：目标侧单帧确认被叠方块落在承载顶面。

        预测位置 = 携带复核刷新的承载 xy（不沿用原放置坐标）；块色候选在容差内
        → CONFIRMED，看不到（推定遮挡）→ INDETERMINATE，显著偏离/滑出 →
        ANOMALOUS（叠放关系标异常，步仍成功）。叠放异常只影响叠放关系，不自动
        改变承载方块的托盘槽固连（与托盘复检四档同口径，判定逻辑共用
        ``_recheck_placement``，不触发方块高度双目重测）。
        """
        return await self._recheck_placement(
            block_color,
            target_color=target_color,
            site=site,
            session_id=session_id,
            motion=motion,
            resolve_predict=lambda _snapshot: support_xy,
            mark_anomalous=lambda reason: self._workspace.mark_block_on_block_anomalous(
                top_instance_id=instance_id, reason=reason
            ),
            write_slideout_exclusion=False,
            log_action="stack_placement_anomaly",
            log_verb="叠放复检异常",
            distance_desc=f"距承载 {target_color} 顶面",
        )

    async def _recheck_placement(
        self,
        block_color: str,
        *,
        target_color: str,
        site,
        session_id: str,
        motion,
        resolve_predict: Callable[[ExplorationSnapshot], tuple[float, float]],
        mark_anomalous: Callable[[str], None],
        write_slideout_exclusion: bool,
        log_action: str,
        log_verb: str,
        distance_desc: str,
    ) -> tuple[PlacementConfirmation, Literal["deviation", "slideout"] | None]:
        """复检四档共享判定（#1333 复检重定义 / #1338 §六.5，入槽/叠放同口径）。

        档 1 预测点容差内有预期色候选 → CONFIRMED；档 2 看不到块色候选（推定
        遮挡）→ INDETERMINATE，不撤销关系不播报；档 3/4 显著偏离/滑出 →
        ANOMALOUS（步仍成功，调用方 failure=None），异常标记回调（入槽固连 /
        叠放关系）标异常；滑出档按 ``write_slideout_exclusion`` 写排除集（仅入槽
        路径开，且只滑出档写入——偏离档位置不可信，写入即毒化「就近已放置排除」）。

        入参参数化两条路径的分叉点：``resolve_predict``（从发布快照解析预测点：
        槽实体中心 vs 承载顶面 xy，缺失槽 = 调用序破坏显式报错）、
        ``mark_anomalous``（``mark_relation_anomalous`` vs
        ``mark_block_on_block_anomalous``）、滑出排除集开关与日志细分。单帧板
        状态检查经 ``observe_at_current`` 走完整观察管线并只消费发布快照，不触发
        方块高度双目重测。
        """
        await self._goto_area_obs("target", motion, reobserve=True)
        with image_stage_scope(
            self._vision,
            TaskImageStage("placement_check", block_color=block_color, target_color=target_color),
        ):
            snapshot = await self._explorer.observe_at_current(
                site=site, stage="placement_check", session_id=session_id, roles=("tray_area",)
            )
            predict_xy = resolve_predict(snapshot)
            # 块色候选 = 发布块观测（含槽上方块标记与独立块；中心缺省候选不参与距离判定）
            block_candidates = [
                block for block in snapshot.active_blocks(color=to_en(block_color)) if block.center_xy_m is not None
            ]
            in_tolerance = [
                block
                for block in block_candidates
                if math.dist(block.center_xy_m, predict_xy) <= SLOT_MATCH_TOLERANCE_M
            ]
            if in_tolerance:
                return PlacementConfirmation.CONFIRMED, None  # 档 1：预测点上有预期色候选
            if not block_candidates:
                return PlacementConfirmation.INDETERMINATE, None  # 档 2：看不到且推定遮挡
        # 档 3/4：显著偏离 / 滑出（步仍成功）
        nearest = min(block_candidates, key=lambda block: math.dist(block.center_xy_m, predict_xy))
        distance = math.dist(nearest.center_xy_m, predict_xy)
        anomaly_reason: Literal["deviation", "slideout"] = "slideout" if distance > _SLIDEOUT_M else "deviation"
        mark_anomalous(f"placement_check_{anomaly_reason}")
        if write_slideout_exclusion and anomaly_reason == "slideout":
            self._workspace.record_slideout_exclusion(nearest.center_xy_m, reason="placement_check_slideout")
        self._log(
            "agent",
            log_action,
            f"{block_color}方块{log_verb}（{anomaly_reason}，{distance_desc} "
            f"{distance * 1000.0:.0f}mm），证据帧 {self._observed_frame(snapshot).image_path}",
        )
        return PlacementConfirmation.ANOMALOUS, anomaly_reason

    def _observed_frame(self, snapshot: ExplorationSnapshot) -> ObservationSnapshot:
        """发布快照携带的观测帧（观察链已消费并提交后的证据帧，只查询不归类）。

        单帧观察管线每次调用发布一帧；取末帧即本次观察的原始证据。
        """
        if not snapshot.observations:
            raise RuntimeError("探索快照无观测帧（observe_at_current 未发布帧？）")
        return snapshot.observations[-1]

    def _tray_at_floor_z(self, tray: TrayObject) -> TrayObject:
        """补全槽底接触高度（#1331 W6/#1358）：板跟随裁决的 TrayObject 候选缺
        槽底接触高度（z=0，follower 只从槽观测取 x/y/angle），消费发布分类后由
        本步按 ``_tray_object`` 同口径补全（槽底平面存档）。"""
        return TrayObject(
            x=tray.x,
            y=tray.y,
            z=self._slot_floor_touch_z(),
            angle=tray.angle,
            capture_pose=tray.capture_pose,
            color=tray.color,
        )

    def _tray_object(self, slot_obs: TraySlotObservation, frame: ObservationSnapshot, color_zh: str) -> TrayObject:
        """槽观测 → 抓放链路消费的 TrayObject：z 统一取槽底接触高度（与
        detect_trays 存档平面口径一致，issue #1332 平面基准）。"""
        return TrayObject(
            x=slot_obs.center_xy_m[0],
            y=slot_obs.center_xy_m[1],
            z=self._slot_floor_touch_z(),
            angle=slot_obs.frame_angle_deg or 0.0,
            capture_pose=frame.capture_pose,
            color=color_zh,
        )

    def _main_site(self, area: Literal["source", "target"]):
        """本区主观察点（sites_for 首个；无可用观察点显式报错）。"""
        sites = self._sites.sites_for(AREA_CANDIDATE_ROLES[area])
        if not sites:
            raise RuntimeError(f"{area} 区无可用观察点（生产配置三主位恒存在，显式错误不兜底）")
        return sites[0]

    async def _goto_area_obs(self, area: Literal["source", "target"], motion, *, reobserve: bool = False) -> None:
        """移动到本区主观察位（sites store 驱动）。

        主位是标准区观察航点时沿用运动流专用观察位动作（复用其档位/姿态语义，
        target 区复测用 reobserve_target）；否则走先验采样动作（任意站位设计）。
        """
        waypoint = self._main_site(area).waypoint
        if waypoint == (SOURCE_AREA_OBS if area == "source" else TARGET_AREA_OBS):
            if area == "source":
                move = motion.move_to_source_observation
            else:
                move = motion.reobserve_target if reobserve else motion.move_to_target_observation
        else:
            move = (
                (lambda: motion.sample_source_prior(waypoint))
                if area == "source"
                else (lambda: motion.sample_target_prior(waypoint))
            )
        await self._goto_obs(waypoint, move)

    async def _goto_obs(self, waypoint: str, move) -> bool:
        """移动到观察位；当前已在该点位（位置容差内）则跳过运动（issue #188），
        跳过视为移动成功（返回 True）。

        返回运动调用结果（bool）：持块观察位等需要「未示教/不可达」判定的调用方
        据此换候选点；区观察位调用方忽略返回值。保持正式任务既有兼容语义；严格
        调试流程会在运动前预检点位。
        """
        target = self._robot.waypoint_pose(waypoint)
        if target is not None:
            pose = await self._robot.get_pose()
            if math.dist((pose.x, pose.y, pose.z), (target.x, target.y, target.z)) < OBS_SKIP_TOLERANCE_M:
                self._log("robot", "obs_skip", f"已在观察位 {waypoint}，跳过 goto")
                return True
        return bool(await move())
