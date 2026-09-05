# SPDX-License-Identifier: Apache-2.0
"""任务二工作区 aggregate(issue #311)。

台面模型(见 CONTEXT.md)的唯一 owner,统一拥有运行场景:

1. **开局建图**:record_mapping 写入建图先验(位置 + 可选框角建档);
   record_tray_baseline 校验后原子提交托盘六槽基线(#1339 W2:完整六槽提交包
   + profile revision + 刚体质量校验,失败无半更新;槽位即建图先验);
2. **开局对齐**:align_at_game_start——建图后与补偿经验的板位姿锚点比对;
3. **局中单步支撑**:方块-槽位固连关系(record_block_on_slot/mark_relation_anomalous,
   issue #1333)、占用查询、就近排除集、先验查询、新局重置;
4. **板跟随裁决**:三信号触发判定(follow_trigger)+ 全板观测裁决(follow_board),
   调用方只消费「继续/中止 + 目标槽位」,不驱动两阶段 interface;
5. **提交顺序**:commit_board_follow——补偿持久化成功后才发布内存先验;
   写盘失败两边一致停在旧世界,返回 False 由调用方走中止路径(无半同步);
   apply_observation_transitions——帧级原子提交(issue #1331 §五/#1357):
   一整帧 transition 元组为提交单位,先验证全部事件,board_moved 复用
   commit_board_follow,再把明确独立移动的已固连方块转 ANOMALOUS,任一验证或
   板提交失败不应用其余内存变化(无半更新)。

固连关系与槽位状态(issue #1333 grilling 4/7):单一事实源 = BlockOnSlotRelation
关系对象 + 托盘基线;占用/配对/排除集/已放置清单全部从关系派生,不存第二份;
tray_slot_state 是纯派生查询(unknown=基线未建/empty=无生效关系/occupied=
confirmed 或 anomalous)。行为语义与原 WorldState/BoardPoseFollower 逐条对应
(B 路线:重构不改行为)。VisionService 只观测、不持有本状态;
calibration/board/pose.py 保持内部纯数学 seam。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.observation.assessment import (
    TRAY_RMS_GATE_M,
    SceneAssessmentContext,
    board_motion_verdict,
)
from embodied_agent.agent.observation.models import (
    BLOCK_ONLY_COLORS,
    BlockObservation,
    BlockOnSlotRelation,
    ExplorationSnapshot,
    ObservationTransition,
    RelationState,
    TrayBaselineSubmission,
)
from embodied_agent.agent.tray_profile.models import TRAY_PROFILE_SLOT_IDS, TrayConstellationProfile
from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    compose,
    estimate_board_transform,
)
from embodied_agent.vision.models import TrayObject
from robot_protocol.colors import to_en, to_zh
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.workspace_keys import (
    constellation_key as _constellation_key,
)
from robot_protocol.workspace_keys import tray_color_zh_from_key

if TYPE_CHECKING:
    from embodied_agent.calibration.compensation.session import PlacementCompensationService

# 位置偏离触发阈值(米):沿用 #272 warning 阈值——槽位间距约 85mm,25mm 远在
# 半间距之下、检测噪声之上。**触发门槛而非移动判定**(#1380):现役语义 = 候选-
# 先验偏离/框角跳变/同色多候选时「是否进入目标选择裁决」(兼残留块误识别闸,
# 把离群候选导向全板裁决而非直接采信);无容差路径下 classify 每帧全板拟合,
# 本门槛不承担避免拟合。「板是否移动」由 assessment.board_motion_verdict
# 统计显著性检验判定(与位移幅值解耦,评审 Spec-P2-2 口径裁决)
_POSITION_TRIGGER_M = 0.025
# 框角跳变触发阈值(度):检测噪声 ~0.5° 之上、90° 折叠边界之内。与
# _POSITION_TRIGGER_M 同口径——目标选择裁决的触发门槛,非移动判定(#1380)
_FRAME_ANGLE_TRIGGER_DEG = 3.0
# 裁决候选与预测槽位的匹配容差(米):检测噪声数 mm 之上、半槽间距之下
_FOLLOW_SELECT_TOLERANCE_M = 0.02

# 单步总失败次数上限(#1400):收敛自 #1398 既有 CARRIED_CONFIRM_MAX_TRIES=3 口径
# (原携带确认最大尝试次数)——单一上限常量、全阶段共享(不再按阶段分别设上限);
# 达到上限后当前步骤跳过(携带复核上限后恢复链按 #1399 语义先行)。
# 失败统计聚合(step_failure_count)归本聚合(workspace 单一事实源),step/task 只上报不自存。
STEP_MAX_FAILURES = 3


class StepFailureStage(StrEnum):
    """单步失败阶段(#1400,失败阶段列表与 #1335 §七.2 逐字对齐)。

    字面量即报告/日志文本,逐位不动:LOCATE_SOURCE/HEIGHT_RESOLVE/PICK/
    CARRY_CONFIRM/BOARD_RECHECK/PLACE/VERIFY。(PLACE 失败返回路径经
    step.execute 检查 place_block 返回值上报;VERIFY 异常按步仍成功收口。
    命名注记:状态机文档(step.py 模块头与 AGENTS.md)用 #1398 文风
    「SOURCE_LOCATE」,与 #1335 §七.2 原文「LOCATE_SOURCE」并存——枚举字面量
    取 #1335 §七.2 原文(issue #1400 指定),检索对账按两个拼写,勿互相覆盖。
    """

    LOCATE_SOURCE = "locate_source"
    HEIGHT_RESOLVE = "height_resolve"
    PICK = "pick"
    CARRY_CONFIRM = "carry_confirm"
    BOARD_RECHECK = "board_recheck"
    PLACE = "place"
    VERIFY = "verify"


@dataclass(frozen=True)
class StepFailureRecord:
    """单步一次阶段失败记录(#1400,workspace 失败统计聚合)。

    失败次数 = 本步记录条数(全阶段共享单一计数);``stage`` 为失败阶段枚举、
    ``reason`` 为失败细目(调用方上报的 AssemblyStepFailure 字面量/细分说明)、
    ``evidence_ids`` 为失败相关证据帧、``recorded_at`` 为 UTC ISO 时间戳。
    """

    stage: StepFailureStage
    reason: str = ""
    evidence_ids: tuple[str, ...] = ()
    recorded_at: str = ""


class StepRecoveryKind(StrEnum):
    """恢复结果种类(#1400,与 #1399 RecoveryOutcome.kind 字面量一一对应)。字面量即报告文本。

    分层缘由:#1399 值对象在 tasks.assembly.models(避免 workspace 反向依赖 tasks
    子包 double 维护该词汇表)。**增删 kind 必须同步两侧**(models.py
    ``RecoveryOutcome.kind`` Literal 与本枚举),映射完整性由
    ``test_workspace.TestStepFailureAndRecovery.test_recovery_kind_vocabularies_locked_1to1``
    参数化锁定——任一侧漏改该测试即红。
    """

    RETURNED_TO_ORIGIN = "returned_to_origin"
    RECOVERY_RELEASED = "recovery_released"
    DROPPED = "dropped"
    NOT_RECOVERED = "not_recovered"


@dataclass(frozen=True)
class StepRecoveryRecord:
    """单步恢复(携带失败恢复链)状态记录(#1400)。

    只记录恢复状态(含 cause/failure_code 细分与证据/轨迹 revision),**不建立
    BlockOnSlotRelation/BlockOnBlockRelation**——恢复释放与携带来回不在工作区
    建立任何放置关系(issue #1399 §八.7 / #1400 决议 5);``snapshot_revision``
    为恢复观察帧快照 revision(与实例轨迹 revision 同序列,#1399 原位放回
    「只发布新的位置/轨迹 revision」的留痕)。
    """

    kind: StepRecoveryKind
    instance_id: str | None = None
    xy_m: tuple[float, float] | None = None
    z_m: float | None = None
    failure_code: str | None = None
    cause: str | None = None
    evidence_ids: tuple[str, ...] = ()
    snapshot_revision: int | None = None


@dataclass(frozen=True)
class StepStats:
    """单步失败统计与恢复状态只读视图(#1400,报告投影唯一消费口)。

    失败统计缺失 = 本步无失败记录(count=0 / stages=());``recovery`` 为 None
    表示本步未发生携带失败恢复(或恢复未记录)。字段全部派生自失败记录序列,
    不另存第二份计数。
    """

    failures: tuple[StepFailureRecord, ...] = ()
    recovery: StepRecoveryRecord | None = None

    @property
    def count(self) -> int:
        """本步总失败次数(全阶段共享单一计数)。"""
        return len(self.failures)

    @property
    def stages(self) -> tuple[str, ...]:
        """失败阶段序列(按发生顺序,字面量值)。"""
        return tuple(record.stage.value for record in self.failures)


@dataclass(frozen=True)
class BlockOnBlockRelation:
    """方块叠放在方块上的关系（叠放专属，issue #1338 §六.4/§六.5）。

    独立于方块-槽位固连关系（``BlockOnSlotRelation``）：被放方块保留自身
    instance_id，与承载方块建立独立关系；不伪装成槽关系、不自动改变承载方块的
    托盘槽固连。``top_instance_id`` = 被叠放（在上的）方块、``support_instance_id``
    = 承载（在下的）方块。
    """

    top_instance_id: str
    support_instance_id: str
    established_by: str
    established_at: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class WorkspaceObject:
    """台面对象身份:种类 + 颜色(中文领域语言)。取代 "B_红"/"T_黄" 魔法字符串的外部流通。"""

    kind: Literal["block", "tray"]
    color: str  # 中文色(领域语言)

    @classmethod
    def block(cls, color: str) -> WorkspaceObject:
        return cls(kind="block", color=color)

    @classmethod
    def tray(cls, color: str) -> WorkspaceObject:
        return cls(kind="tray", color=color)

    @property
    def constellation_key(self) -> str:
        """英文缝键("T_RED" 式):建图内存键与 constellation/补偿路由/样本落盘跨层契约的唯一生产者(issue #390)。

        公式已下沉 robot_protocol.workspace_keys(issue #678:calibration 侧消费不再
        反向依赖 agent);颜色经 to_en 归一(中/英输入均可,输出逐位稳定),中文只留在展示/语音层。
        """
        return _constellation_key(self.kind, self.color)


class BoardFollowAction(str, Enum):
    """局中跟随裁决动作。"""

    FOLLOW = "follow"
    ABORT = "abort"


class BoardAlignResult(str, Enum):
    """开局锚点比对结果。"""

    ALIGNED = "aligned"
    BOOTSTRAP = "bootstrap"
    NOOP = "noop"
    FAILED = "failed"


class BoardFollowTrigger(StrEnum):
    """局中跟随触发信号词（三信号）。字面量即日志文本,逐位不动。

    （视觉搜索恢复信号 SEARCH_RECOVERY 已随 #1333 W3b-B2 视觉搜索退役删除。）
    """

    AMBIGUITY = "ambiguity"
    POSITION_DEVIATION = "position_deviation"
    FRAME_ANGLE_JUMP = "frame_angle_jump"


class BoardAbortReason(StrEnum):
    """跟随裁决中止原因词(播报映射 _ABORT_REASON_TEXT 的键)。字面量即日志/断言文本,逐位不动。"""

    MISIDENTIFICATION = "misidentification"
    UNRECONSTRUCTABLE = "unreconstructable"
    NO_PRIOR = "no_prior"
    PERSIST_FAILED = "persist_failed"


class SlotState(StrEnum):
    """托盘槽位三态(纯派生,不存第二份;issue #1333 grilling 4/7 决议 1)。

    unknown=托盘基线未建立;empty=基线已建且无生效固连关系;occupied=存在
    confirmed 或 anomalous 关系(固连未撤销不降级)。观测层可见性(被遮挡等)
    归 TraySlotObservation,不进本状态。
    """

    UNKNOWN = "unknown"
    EMPTY = "empty"
    OCCUPIED = "occupied"


@dataclass(frozen=True)
class BoardAdjudication:
    """一次局中跟随裁决的结果。tray 为裁决后目标托盘对象(FOLLOW 时必有)。"""

    action: BoardFollowAction
    tray: TrayObject | None = None
    transform: BoardTransform | None = None
    reason: BoardAbortReason | None = None


@dataclass(frozen=True)
class ObservationCommitResult:
    """一帧观察事件元组的工作区原子提交结果（issue #1331 §八 / #1357）。

    - applied=True：全部事件验证通过且板提交成功，明确独立移动（moved）的
      已固连方块已转 ANOMALOUS；
    - applied=False：任一验证或板提交失败，旧基线与固连关系保持不变（无半更新），
      reason 给出失败原因；
    - board_revision：提交后的板状态版本号（每次成功板基线提交 +1，与
      ``commit_board_follow`` 共享单点计数）；
    - changed_instance_ids：本帧被转为 ANOMALOUS 的实例 ID（moved 且已
      CONFIRMED 固连，按事件序）。
    """

    applied: bool
    board_revision: int
    changed_instance_ids: tuple[str, ...]
    reason: str


# 观察事件合法词表（ObservationTransition.kind 的字面量全集，运行时防御校验用）
_VALID_TRANSITION_KINDS = frozenset(
    {
        "new",
        "stable",
        "moved",
        "occluded",
        "reappeared",
        "ambiguous",
        "board_moved",
        "board_inconsistent",
        "capture_failed",
    }
)


class AssemblyWorkspace:
    """任务二工作区 aggregate。占用检查、消歧排除、固连关系与建图先验的唯一事实来源。"""

    def __init__(
        self,
        compensation: PlacementCompensationService,
        log: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._compensation = compensation
        self._log = log or (lambda domain, event, message: None)
        # 方块-槽位固连关系(instance_id → 关系;frozen 值对象,状态演进 = 整条替换,
        # issue #1333 grilling 4/7)
        self._relations: dict[str, BlockOnSlotRelation] = {}
        # 方块叠放在方块上的关系(叠放专属独立表,issue #1338 §六.4——被叠方块
        # instance_id → 关系;不并入 _relations,不伪装成槽固连)
        self._block_on_block: dict[str, BlockOnBlockRelation] = {}
        # 实例色登记(instance_id → 英文色):探索快照发布时登记,旧中文色查询经此反查
        self._instance_colors: dict[str, str] = {}
        # 托盘六槽基线(槽键 "T_RED" 式 → 基坐标);None = 基线未建(槽状态一律 unknown)
        self._tray_baseline: dict[str, tuple[float, float]] | None = None
        self._tray_baseline_angles: dict[str, float] = {}
        # 基线 local→world 变换(#1380/#1373):record_tray_baseline 校验拟合产物,
        # 板跟随提交时随 M 复合更新——classify 无容差路径 M = relative_transform(
        # T_frame, 本变换) 的基准;经 observation_context() 的
        # SceneAssessmentContext.baseline_transform 导出
        self._tray_baseline_transform: BoardTransform | None = None
        # 当前探索快照(publish_exploration 发布,current_exploration 查询)
        self._exploration: ExplorationSnapshot | None = None
        # 建图先验:英文缝键 "T_RED" 式(WorkspaceObject.constellation_key) -> 平均基坐标
        self._mapped: dict[str, tuple[float, float]] = {}
        # 建图框角建档(issue #273):仅 T_ 槽位(刚性整板)记录,纯旋转移动的触发信号;
        # B_ 块每局随机摆放,角度无建档意义
        self._mapped_frame_angles: dict[str, float] = {}
        # 复检「滑出」档的额外排除圆心(世界固定点,不随板跟随传播;与基线派生
        # 圆心合流返回,保序去重口径见 placed_exclusions)
        self._slideout_exclusions: list[tuple[float, float]] = []
        # 板状态版本号:每次 commit_board_follow 成功提交 +1(板基线唯一提交点,
        # apply_observation_transitions 的结果携带当前版本供调用方判定板是否变动)
        self._board_revision = 0
        # 单步失败统计(#1400,全阶段共享单一计数):step_seq → 失败记录序列
        # (frozen 值对象,状态演进 = 整条替换,与 _relations 同口径)
        self._step_failures: dict[int, tuple[StepFailureRecord, ...]] = {}
        # 单步恢复状态(#1400):step_seq → 恢复结果记录(同一步恢复以最后一条为准,
        # 覆盖替换;恢复状态只记录,不建立任何放置关系)
        self._recoveries: dict[int, StepRecoveryRecord] = {}

    # ─── 场景 3:局中单步支撑 ───

    def reset_game(self) -> None:
        """清空(新一局装配开始前调用):固连关系、实例色登记、托盘基线、探索快照、
        滑出排除集、单步失败统计/恢复状态与既有建图先验全部随新局清空(点位配置
        持久化不跨局)。"""
        self._relations.clear()
        self._block_on_block.clear()
        self._instance_colors.clear()
        self._tray_baseline = None
        self._tray_baseline_angles.clear()
        self._tray_baseline_transform = None
        self._exploration = None
        self._mapped.clear()
        self._mapped_frame_angles.clear()
        self._slideout_exclusions.clear()
        self._step_failures.clear()
        self._recoveries.clear()

    # ─── 固连关系(单一事实源;占用/配对/排除集全部由此派生) ───

    def record_block_on_slot(self, *, instance_id: str, slot_id: str, reason: str) -> None:
        """建立/覆盖方块-槽位固连关系为 CONFIRMED。

        释放成功、抬升结束且运动链无异常后调用(issue #1333 grilling 6/7 v2);
        看不到槽内方块或黑框完整不撤销关系,异常经 mark_relation_anomalous 标记。
        """
        self._relations[instance_id] = BlockOnSlotRelation(
            instance_id=instance_id,
            slot_id=slot_id,
            state=RelationState.CONFIRMED,
            established_by=reason,
            established_at=datetime.now(timezone.utc).isoformat(),
            evidence_ids=(),
        )

    def mark_relation_anomalous(self, *, instance_id: str, reason: str) -> None:
        """固连关系标记异常(CONFIRMED→ANOMALOUS,evidence 追加异常证据)。

        anomalous 关系仍占槽(防重复放置),但不再作为构型锚点;无关系抛 KeyError,
        已 invalidated 抛 ValueError(世界系不可信的关系不可复活)。
        """
        relation = self._relations.get(instance_id)
        if relation is None:
            raise KeyError(f"方块 {instance_id} 无固连关系,无法标记异常")
        if relation.state is RelationState.INVALIDATED:
            raise ValueError(f"方块 {instance_id} 固连关系已失效(invalidated),不可标记异常")
        self._relations[instance_id] = replace(
            relation,
            state=RelationState.ANOMALOUS,
            evidence_ids=relation.evidence_ids + (reason,),
        )

    def relation_for_block(self, instance_id: str) -> BlockOnSlotRelation | None:
        """方块实例的固连关系;未建立返回 None。"""
        return self._relations.get(instance_id)

    def relations_for_slot(self, slot_id: str) -> tuple[BlockOnSlotRelation, ...]:
        """槽位的全部固连关系(含异常关系,消费方按状态裁决)。"""
        return tuple(relation for relation in self._relations.values() if relation.slot_id == slot_id)

    def _active_relations(self) -> tuple[BlockOnSlotRelation, ...]:
        """生效中的固连关系(CONFIRMED/ANOMALOUS;INVALIDATED 已撤销不占槽)。"""
        return tuple(
            relation for relation in self._relations.values() if relation.state is not RelationState.INVALIDATED
        )

    def is_tray_occupied(self, tray_color: str) -> bool:
        """目标托盘是否已被(自己)放置的方块占用(固连关系派生;异常关系仍占槽)。"""
        slot_id = _constellation_key("tray", tray_color)
        return any(relation.slot_id == slot_id for relation in self._active_relations())

    def placement_of(self, block_color: str) -> str | None:
        """某方块放进了哪个托盘(中文色);未放置返回 None。"""
        en = to_en(block_color)
        for instance_id, color in self._instance_colors.items():
            if color != en:
                continue
            relation = self._relations.get(instance_id)
            if relation is not None and relation.state is not RelationState.INVALIDATED:
                return tray_color_zh_from_key(relation.slot_id)
        return None

    def register_instance_color(self, instance_id: str, color: str) -> None:
        """登记实例色（英文色归一，中文输入亦可）。消费方 = 装配步：多目测量得到
        instance_id 后、固连建立前后登记；``placement_of``/``placed_blocks`` 的
        派生依赖它（探索快照发布也会登记，本方法供装配步等非快照路径先行登记）。"""
        self._instance_colors[instance_id] = to_en(color)

    def instance_color(self, instance_id: str) -> str | None:
        """实例已登记颜色（英文色）；未登记返回 None。板跟随标记锚点等消费方使用。"""
        return self._instance_colors.get(instance_id)

    def placed_exclusions(self) -> tuple[tuple[float, float], ...]:
        """就近排除集:已确认放置方块的基坐标 + 复检「滑出」档写入的额外圆心,保序去重。

        - 基线派生圆心:CONFIRMED 关系对应基线槽坐标(保插入序去重);板跟随时
          基线随 M 传播,排除圆心自动跟随。
        - 额外圆心:``record_slideout_exclusion`` 收集的滑出方块位置(世界固定点,
          不随板跟随传播)。
        anomalous 关系不进排除集——放置位置不可信时写入即毒化「就近已放置排除」
        (issue #273 修复失败不毒化口径延续)。
        """
        if self._tray_baseline is not None:
            centers = [
                self._tray_baseline[relation.slot_id]
                for relation in self._relations.values()
                if relation.state is RelationState.CONFIRMED and relation.slot_id in self._tray_baseline
            ]
            centers.extend(self._slideout_exclusions)
        else:
            centers = list(self._slideout_exclusions)
        return tuple(dict.fromkeys(centers))

    def record_slideout_exclusion(self, xy: tuple[float, float], *, reason: str) -> None:
        """复检「滑出」档把滑出方块位置写入排除集(世界固定点,不随板跟随传播)。

        本方法只收集额外圆心;``placed_exclusions()`` 返回「基线派生 + 额外圆心」
        拼接去重(保序口径与现有一致)。reason 仅落日志(滑出判据来源)。
        """
        self._log("agent", "slideout_exclusion", f"滑出排除圆心 {xy}（{reason}）")
        self._slideout_exclusions.append(xy)

    def placed_blocks(self) -> tuple[tuple[str, str], ...]:
        """已确认放置的 (方块色, 托盘色) 清单(中文)——全板观测的仅中心观测点来源(ADR 0013)。"""
        return tuple(
            (to_zh(self._instance_colors[relation.instance_id]), tray_color_zh_from_key(relation.slot_id))
            for relation in self._relations.values()
            if relation.state is RelationState.CONFIRMED and relation.instance_id in self._instance_colors
        )

    def tray_slot_state(self, slot_id: str) -> SlotState:
        """托盘槽位三态(纯派生,不存第二份):基线未建 unknown;有 CONFIRMED/ANOMALOUS
        关系 occupied(固连未撤销不降级);否则 empty。"""
        if self._tray_baseline is None:
            return SlotState.UNKNOWN
        if any(
            relation.state in (RelationState.CONFIRMED, RelationState.ANOMALOUS)
            for relation in self.relations_for_slot(slot_id)
        ):
            return SlotState.OCCUPIED
        return SlotState.EMPTY

    # ─── 叠放关系(BlockOnBlockRelation,issue #1338 §六.4:独立于槽固连单一事实源) ───

    def record_block_on_block(self, *, top_instance_id: str, support_instance_id: str, reason: str) -> None:
        """建立方块叠放关系（叠放完成后调用；被叠方块保留自身 instance_id）。

        只写独立叠放表，不伪造/改写承载方块的托盘槽固连关系；同一被叠方块
        再次叠放 = 覆盖（与槽固连 replace 口径一致）。
        """
        self._block_on_block[top_instance_id] = BlockOnBlockRelation(
            top_instance_id=top_instance_id,
            support_instance_id=support_instance_id,
            established_by=reason,
            established_at=datetime.now(timezone.utc).isoformat(),
            evidence_ids=(),
        )

    def mark_block_on_block_anomalous(self, *, top_instance_id: str, reason: str) -> None:
        """叠放关系标记异常（evidence 追加异常证据）。

        叠放异常只影响叠放关系，不自动改变承载方块的托盘槽固连（§六.5）；无叠放
        关系抛 KeyError。叠放关系无三态（只有已建立），异常以 evidence 留痕。
        """
        relation = self._block_on_block.get(top_instance_id)
        if relation is None:
            raise KeyError(f"方块 {top_instance_id} 无叠放关系,无法标记异常")
        self._block_on_block[top_instance_id] = replace(relation, evidence_ids=relation.evidence_ids + (reason,))

    def block_on_block_relation(self, instance_id: str) -> BlockOnBlockRelation | None:
        """被叠方块实例的叠放关系;未建立返回 None。"""
        return self._block_on_block.get(instance_id)

    def block_on_block_support(self, instance_id: str) -> str | None:
        """被叠方块实例的承载方块 instance_id;未建立返回 None。"""
        relation = self._block_on_block.get(instance_id)
        return relation.support_instance_id if relation is not None else None

    def block_on_block_supported(self, support_instance_id: str) -> tuple[str, ...]:
        """直接叠放在承载方块之上的被叠方块实例清单（不递归派生）。"""
        return tuple(
            relation.top_instance_id
            for relation in self._block_on_block.values()
            if relation.support_instance_id == support_instance_id
        )

    # ─── 单步失败统计与恢复状态(#1400:workspace 聚合,step/task 只上报不自存) ───

    def update_step_failure(
        self,
        *,
        step_seq: int,
        stage: StepFailureStage,
        reason: str = "",
        evidence_ids: tuple[str, ...] = (),
    ) -> None:
        """单步失败记录唯一入口(#1400):失败阶段 + 次数累计。

        全阶段共享单一计数(``step_failure_count`` = 本步记录条数,不按阶段分别
        设额度);失败阶段在记录时校验合法(先验证后提交,失败不半更新——与
        ``apply_observation_transitions`` 帧级原子纪律同口径)。每一步的失败
        序列持续累计到步级上限 ``STEP_MAX_FAILURES``,达到上限后当前步骤跳过
        (跳过判定归调用方——携带复核上限后恢复链按 #1399 语义先行)。
        """
        if not isinstance(stage, StepFailureStage):
            raise ValueError(f"非法失败阶段: {stage!r}（须为 StepFailureStage 成员）")
        record = StepFailureRecord(
            stage=stage,
            reason=reason,
            evidence_ids=tuple(evidence_ids),
            recorded_at=datetime.now(timezone.utc).isoformat(),
        )
        # 状态演进 = 整条替换(追加新记录,frozen 值对象)
        self._step_failures[step_seq] = self._step_failures.get(step_seq, ()) + (record,)

    def record_recovery_release(
        self,
        *,
        step_seq: int,
        kind: StepRecoveryKind,
        instance_id: str | None = None,
        xy_m: tuple[float, float] | None = None,
        z_m: float | None = None,
        failure_code: str | None = None,
        cause: str | None = None,
        evidence_ids: tuple[str, ...] = (),
        snapshot_revision: int | None = None,
    ) -> None:
        """单步恢复状态记录唯一入口(#1400):原位放回/安全释放/明确掉落/未恢复。

        只记录恢复状态(含 cause/failure_code 细分与证据/轨迹快照 revision),
        **不调用 record_block_on_slot/record_block_on_block、不建立任何放置关系**
        (恢复释放与携带失败不是放置动作)。kind 校验后原子写入(同一步重复记录
        以最后一条覆盖,单字典替换 = 无半更新)。
        """
        if not isinstance(kind, StepRecoveryKind):
            raise ValueError(f"非法恢复结果种类: {kind!r}（须为 StepRecoveryKind 成员）")
        self._recoveries[step_seq] = StepRecoveryRecord(
            kind=kind,
            instance_id=instance_id,
            xy_m=xy_m,
            z_m=z_m,
            failure_code=failure_code,
            cause=cause,
            evidence_ids=tuple(evidence_ids),
            snapshot_revision=snapshot_revision,
        )

    def step_stats(self, step_seq: int) -> StepStats:
        """单步失败统计与恢复状态只读视图(#1400,报告投影唯一消费口)。

        无记录返回空统计(``StepStats()``),不抛异常。
        """
        return StepStats(
            failures=self._step_failures.get(step_seq, ()),
            recovery=self._recoveries.get(step_seq),
        )

    def step_failure_count(self, step_seq: int) -> int:
        """本步总失败次数(全阶段共享单一计数;无记录 = 0)。"""
        return len(self._step_failures.get(step_seq, ()))

    # ─── 托盘基线与探索快照 ───

    def record_tray_baseline(self, submission: TrayBaselineSubmission, *, profile: TrayConstellationProfile) -> None:
        """校验后原子提交托盘六槽基线（#1339 W2 / issue #1377）。

        完整六槽 + profile revision + 质量校验全部通过才提交；任一校验失败抛
        ValueError 且**不做部分写入**（旧基线/建图先验保持不变）：

        1. ``submission.slots`` 恰六条、slot_id 集合恰为六色槽键、无重复；
        2. ``submission.profile_revision == profile.revision``（版本不匹配显式失败）；
        3. 六槽对 profile 局部构型刚体拟合（``estimate_board_transform``）非 None
           且 RMS ≤ ``TRAY_RMS_GATE_M``（非刚体构型不一致 = PROFILE_MISMATCH
           语义显式失败）；
        4. 每槽 ``center_xy_m`` 有限。

        通过后写入 ``_tray_baseline``/``_tray_baseline_angles``/``_mapped``/
        ``_mapped_frame_angles``（槽位即建图先验；``BLOCK_ONLY_COLORS`` 过滤
        防御保留——托盘点帧的 ``T_CYAN`` 式纯块色候选形态合法但永不匹配六槽
        基线，写入即污染基线/建图先验）。
        """
        slot_ids = [slot.slot_id for slot in submission.slots]
        if len(slot_ids) != len(TRAY_PROFILE_SLOT_IDS):
            raise ValueError(f"托盘基线提交必须恰六槽，收到 {len(slot_ids)} 条")
        if len(set(slot_ids)) != len(slot_ids):
            raise ValueError("托盘基线提交 slot_id 重复")
        if set(slot_ids) != set(TRAY_PROFILE_SLOT_IDS):
            raise ValueError(f"托盘基线提交 slot_id 集合必须恰为六色槽键，收到 {sorted(set(slot_ids))}")
        if submission.profile_revision != profile.revision:
            raise ValueError(
                f"托盘基线提交依据的档案 revision {submission.profile_revision} 与当前档案 "
                f"{profile.revision} 不一致（版本不匹配）"
            )
        for slot in submission.slots:
            if not (math.isfinite(slot.center_xy_m[0]) and math.isfinite(slot.center_xy_m[1])):
                raise ValueError(f"托盘基线提交槽 {slot.slot_id} 中心坐标非有限值: {slot.center_xy_m}")
        profile_by_id = {slot.slot_id: slot for slot in profile.slots}
        fitted = estimate_board_transform(
            observed={
                slot.slot_id: SlotObservation(
                    x_m=slot.center_xy_m[0], y_m=slot.center_xy_m[1], frame_angle_deg=slot.frame_angle_deg
                )
                for slot in submission.slots
            },
            anchor={
                slot_id: SlotObservation(
                    x_m=profile_by_id[slot_id].x_m,
                    y_m=profile_by_id[slot_id].y_m,
                    frame_angle_deg=profile_by_id[slot_id].direction_deg,
                )
                for slot_id in slot_ids
                if slot_id in profile_by_id
            },
        )
        if fitted is None or fitted.rms_residual_m > TRAY_RMS_GATE_M:
            rms_text = "不可重建" if fitted is None else f"RMS {fitted.rms_residual_m * 1000.0:.1f}mm 超闸"
            raise ValueError(f"托盘基线提交与静态档案构型不一致（{rms_text}，PROFILE_MISMATCH），拒绝提交")

        baseline: dict[str, tuple[float, float]] = {}
        angles: dict[str, float] = {}
        for slot in submission.slots:
            if slot.color not in BLOCK_ONLY_COLORS:
                baseline[slot.slot_id] = slot.center_xy_m
                if slot.frame_angle_deg is not None:
                    angles[slot.slot_id] = slot.frame_angle_deg
        self._tray_baseline = baseline
        self._tray_baseline_angles = angles
        # 基线 local→world 变换 = 校验拟合产物(#1380/#1373:classify 无容差路径的
        # M 基准;板跟随时随 M 复合更新)
        self._tray_baseline_transform = fitted
        self._mapped.update(baseline)
        self._mapped_frame_angles.update(angles)

    def publish_exploration(self, snapshot: ExplorationSnapshot) -> None:
        """发布当前探索快照,并从实体观测登记实例色(instance_id → 英文色)。"""
        self._exploration = snapshot
        for entity in snapshot.entities:
            if isinstance(entity, BlockObservation):
                self._instance_colors[entity.instance_id] = entity.color

    def current_exploration(self) -> ExplorationSnapshot | None:
        """当前探索快照;未发布返回 None。"""
        return self._exploration

    def observation_context(self) -> SceneAssessmentContext:
        """一次性导出不可变单帧评估上下文（issue #1331 W3 + #1380/#1373）。

        评估函数不得接收可变 workspace 对象，只消费本方法导出的不可变快照：
        tray_baseline = 槽键("T_RED" 式)→基线槽观测(含框角建档)，
        relations = 当前全部固连关系(含 ANOMALOUS，评估层按状态裁决，
        ANOMALOUS 不入板锚点)，instance_colors = 实例色登记(instance_id→英文色)，
        baseline_transform = 基线 local→world 变换(classify 无容差路径的 M 基准；
        None = 基线未建，降级路径自然成立，【删除时限：#1351 联合验收后删除降级
        路径】)。profile 由 explorer 会话注入(本方法不导出——档案不在 workspace
        状态内)。
        """
        return SceneAssessmentContext(
            tray_baseline=tuple(self.tray_constellation().items()),
            relations=tuple(self._relations.values()),
            instance_colors=tuple(self._instance_colors.items()),
            baseline_transform=self._tray_baseline_transform,
        )

    # ─── 场景 1:开局建图 ───

    def record_mapping(
        self, obj: WorkspaceObject, base_xy: tuple[float, float], *, frame_angle_deg: float | None = None
    ) -> None:
        """写入建图平均位置。框角建档可选(仅 T_ 槽位有意义)。"""
        self._mapped[obj.constellation_key] = base_xy
        if frame_angle_deg is None:
            self._mapped_frame_angles.pop(obj.constellation_key, None)
        else:
            self._mapped_frame_angles[obj.constellation_key] = frame_angle_deg

    def mapped_count(self) -> int:
        """建图先验条数(建图完成日志口径)。"""
        return len(self._mapped)

    def prior_positions(self, obj: WorkspaceObject) -> tuple[tuple[float, float], ...]:
        """先验位置清单(清单语义里程碑预留形状;现行实现恰为 0 或 1 个)。"""
        xy = self._mapped.get(obj.constellation_key)
        return (xy,) if xy is not None else ()

    def prior_frame_angle(self, obj: WorkspaceObject) -> float | None:
        """建图框角建档值(mod 90 折叠规范角,度);未建档返回 None。"""
        return self._mapped_frame_angles.get(obj.constellation_key)

    def tray_constellation(self) -> dict[str, SlotObservation]:
        """T_ 槽位建图先验 → constellation(英文键 SlotObservation,board_pose seam 口径)。"""
        return {
            key: SlotObservation(x_m=xy[0], y_m=xy[1], frame_angle_deg=self._mapped_frame_angles.get(key))
            for key, xy in self._mapped.items()
            if key.startswith("T_")
        }

    # ─── 场景 4:板跟随裁决 ───

    def follow_trigger(
        self, target_color: str, tray_xy: tuple[float, float], tray_angle: float | None, *, available_count: int
    ) -> BoardFollowTrigger | None:
        """三信号判定:同色多候选歧义 / 位置偏离先验 / 框角跳变。无信号返回 None。

        ``tray_angle=None`` 表示无角度证据:跳过框角跳变判定(其余两信号照常)。
        """
        target = WorkspaceObject.tray(target_color)
        if available_count > 1:
            return BoardFollowTrigger.AMBIGUITY
        priors = self.prior_positions(target)
        if priors:
            hint = priors[0]
            if math.hypot(tray_xy[0] - hint[0], tray_xy[1] - hint[1]) > _POSITION_TRIGGER_M:
                return BoardFollowTrigger.POSITION_DEVIATION
        prior_angle = self.prior_frame_angle(target)
        if tray_angle is not None and prior_angle is not None:
            jump = abs(wrap_yaw_deviation_deg(tray_angle - prior_angle))
            if jump > _FRAME_ANGLE_TRIGGER_DEG:
                return BoardFollowTrigger.FRAME_ANGLE_JUMP
        return None

    async def follow_board(
        self,
        *,
        target_color: str,
        candidates: Sequence[TrayObject],
        observed: dict[str, SlotObservation],
        trigger: BoardFollowTrigger,
    ) -> BoardAdjudication:
        """触发后裁决:全板观测估计 M → 选中槽身份交叉验证 → 跟随或中止。

        M 显著性 = ``assessment.board_motion_verdict`` 统计检验(平移/旋转超出
        拟合不确定度 confidence 倍;#1380:与位移幅值解耦,无固定 mm/° 门槛)——
        不显著的 M 只裁决候选、不写补偿;显著的 M 进入提交顺序。

        跟随的提交顺序:补偿持久化成功后才发布内存先验(commit_board_follow);
        持久化失败 → ABORT(persist_failed),先验与经验一致停在旧世界。
        """
        expected = self.tray_constellation()
        transform = estimate_board_transform(observed=observed, anchor=expected)
        if transform is None:
            self._log(
                "agent",
                "board_follow_abort",
                f"板位姿不可重建(触发 {trigger},检出 {len(observed)} 槽)——特征不足或几何矛盾,中止该步",
            )
            return BoardAdjudication(action=BoardFollowAction.ABORT, reason=BoardAbortReason.UNRECONSTRUCTABLE)

        anchor_slot = expected.get(WorkspaceObject.tray(target_color).constellation_key)
        if anchor_slot is None:
            self._log("agent", "board_follow_abort", f"{target_color} 无建图先验,无法裁决候选身份,中止该步")
            return BoardAdjudication(
                action=BoardFollowAction.ABORT, reason=BoardAbortReason.NO_PRIOR, transform=transform
            )

        predicted = transform.apply_point(anchor_slot.x_m, anchor_slot.y_m)
        distances = [(math.hypot(obj.x - predicted[0], obj.y - predicted[1]), obj) for obj in candidates]
        matches = [(distance, obj) for distance, obj in distances if distance <= _FOLLOW_SELECT_TOLERANCE_M]
        if not matches:
            self._log(
                "agent",
                "board_follow_abort",
                f"{target_color} 选中候选不在板几何上(触发 {trigger})——疑似残留块误识别,中止该步",
            )
            return BoardAdjudication(
                action=BoardFollowAction.ABORT, reason=BoardAbortReason.MISIDENTIFICATION, transform=transform
            )
        selected = min(matches, key=lambda entry: entry[0])[1]

        if board_motion_verdict(transform):
            if not await self.commit_board_follow(transform, observed):
                self._log(
                    "agent",
                    "board_follow_abort",
                    f"板位姿跟随持久化失败(触发 {trigger})——先验与补偿经验一致停在旧世界,中止该步",
                )
                return BoardAdjudication(
                    action=BoardFollowAction.ABORT, reason=BoardAbortReason.PERSIST_FAILED, transform=transform
                )
            self._log(
                "agent",
                "board_follow_applied",
                f"板位姿跟随(触发 {trigger}):平移 ({transform.dx_m * 1000.0:+.1f}, "
                f"{transform.dy_m * 1000.0:+.1f})mm 旋转 {transform.rotation_deg:+.2f}°,"
                f"inlier {transform.inlier_count},RMS {transform.rms_residual_m * 1000.0:.2f}mm;"
                "建议跑一轮验证模式确认跟随后精度",
            )
        else:
            self._log(
                "agent",
                "board_follow_resolve",
                f"触发 {trigger} 经全板观测裁决:M 未过拟合不确定度显著闸(平移 "
                f"{math.hypot(transform.dx_m, transform.dy_m) * 1000.0:.1f}mm,"
                f"旋转 {transform.rotation_deg:+.2f}°),仅裁决候选、不写补偿",
            )
        return BoardAdjudication(action=BoardFollowAction.FOLLOW, tray=selected, transform=transform)

    # ─── 场景 5:提交顺序 ───

    async def commit_board_follow(self, transform: BoardTransform, observed_anchor: dict[str, SlotObservation]) -> bool:
        """板跟随提交:补偿持久化成功后才发布内存先验。写盘失败返回 False,内存不动。"""
        try:
            await self._compensation.apply_board_follow(transform, observed_anchor)
        except Exception:  # noqa: BLE001 - 持久化失败必须收敛为「不发布」,不外抛半同步
            self._log(
                "agent",
                "board_follow_persist_failed",
                "补偿经验持久化失败——建图先验不发布,两侧一致停在旧板位姿",
            )
            return False
        self._apply_board_transform(transform)
        self._board_revision += 1
        return True

    async def apply_observation_transitions(
        self,
        transitions: Sequence[ObservationTransition],
    ) -> ObservationCommitResult:
        """帧级原子提交（issue #1331 §5/§八，#1357 W5）。

        提交单位是一整帧的 transition 元组，顺序与语义固定（§5.1-5.5）：
        1. 先验证全部事件（非法事件/一帧多个 board_moved/板事件缺变换/基线未建
           /moved 缺实例 → applied=False 且不应用任何变化）；
        2. board_moved 复用 ``commit_board_follow()``（补偿持久化成功后才发布
           基线传播；禁止复制第二套刚体拟合/传播数学）；无板事件则板基线不动；
        3. 板提交成功后，把明确独立移动（moved）的已固连（CONFIRMED）方块关系
           转 ANOMALOUS（经 ``mark_relation_anomalous()`` 内部路径）；
        4. occluded/reappeared/capture_failed 不撤销固连关系；
        5. 任一验证或板提交失败 → 返 applied=False，旧基线与固连关系保持不变
           （不得半更新）。

        现有 ``record_block_on_slot()``/``mark_relation_anomalous()`` 保持为动作
        完成/显式维护接口不变；观察链一律经本入口提交，不得绕过逐项调用。

        board_inconsistent 事件不修改旧基线（INCONSISTENT 保留旧状态——证据矛盾
        时既不传播也不回滚；禁止按旧坐标执行动作由消费方承接，W6 放置前复核闸
        经 ``assessment.recheck_board_state`` 三态消费，#1380）。
        """
        # ① 先验证全部事件与板状态可用性（不做任何内存变化）
        board_events = [transition for transition in transitions if transition.kind == "board_moved"]
        if len(board_events) > 1:
            return ObservationCommitResult(
                applied=False,
                board_revision=self._board_revision,
                changed_instance_ids=(),
                reason=f"一帧最多一个 board_moved 事件（实际 {len(board_events)} 个）",
            )
        for transition in transitions:
            if transition.kind not in _VALID_TRANSITION_KINDS:
                return ObservationCommitResult(
                    applied=False,
                    board_revision=self._board_revision,
                    changed_instance_ids=(),
                    reason=f"非法观察事件 kind={transition.kind}",
                )
        board = board_events[0] if board_events else None
        if board is not None:
            if board.board_transform is None:
                return ObservationCommitResult(
                    applied=False,
                    board_revision=self._board_revision,
                    changed_instance_ids=(),
                    reason="board_moved 事件缺少 board_transform",
                )
            if self._tray_baseline is None:
                return ObservationCommitResult(
                    applied=False,
                    board_revision=self._board_revision,
                    changed_instance_ids=(),
                    reason="托盘基线未建，无法提交板移动",
                )
        for transition in transitions:
            if transition.kind == "moved" and transition.instance_id is None:
                return ObservationCommitResult(
                    applied=False,
                    board_revision=self._board_revision,
                    changed_instance_ids=(),
                    reason="moved 事件缺少 instance_id",
                )

        # ② 板先：board_moved 复用 commit_board_follow（持久化成功才发布基线）
        if board is not None:
            assert board.board_transform is not None
            # 观测锚点 = 当前基线槽位经板先拟合变换传播（拟合数学已在评估层完成，
            # 此处只施加 M；与基线传播同口径，禁止复制第二套刚体拟合）
            observed = {key: board.board_transform.apply_slot(slot) for key, slot in self.tray_constellation().items()}
            if not await self.commit_board_follow(board.board_transform, observed):
                return ObservationCommitResult(
                    applied=False,
                    board_revision=self._board_revision,
                    changed_instance_ids=(),
                    reason="板位姿跟随持久化失败——旧基线与固连关系保持不变",
                )

        # ③ 块后：明确独立移动的已固连方块关系转 ANOMALOUS（经 mark_relation_anomalous）
        changed: list[str] = []
        for transition in transitions:
            if transition.kind != "moved" or transition.instance_id is None:
                continue
            relation = self._relations.get(transition.instance_id)
            if relation is None or relation.state is not RelationState.CONFIRMED:
                continue
            self.mark_relation_anomalous(
                instance_id=transition.instance_id,
                reason=f"observe_moved:{transition.reason}",
            )
            changed.append(transition.instance_id)
        return ObservationCommitResult(
            applied=True,
            board_revision=self._board_revision,
            changed_instance_ids=tuple(changed),
            reason="ok",
        )

    # ─── 场景 2:开局对齐 ───

    async def align_at_game_start(self) -> BoardAlignResult:
        """开局建图后与板位姿锚点对齐(纯比对计算,不动内存先验——建图已是新板位姿)。"""
        observed = self.tray_constellation()
        if len(observed) < 3:
            self._log("agent", "board_align_skip", f"建图槽位不足({len(observed)}),跳过锚点比对")
            return BoardAlignResult.NOOP
        anchor = self._compensation.board_anchor
        if anchor is None:
            await self._compensation.set_board_anchor(observed, reason="开局建图自举(板未动默认假设)")
            return BoardAlignResult.BOOTSTRAP
        transform = estimate_board_transform(observed=observed, anchor=anchor)
        if transform is None:
            # 锚点比对失败 = 补偿经验与现况关系不明;局中触发器对新鲜建图失明,必须显式告警
            self._log(
                "agent",
                "board_align_failed",
                "板位姿锚点比对不可重建——补偿经验与当前板位姿关系不明,请检查现场后重学或复位经验",
            )
            return BoardAlignResult.FAILED
        if not board_motion_verdict(transform):
            return BoardAlignResult.NOOP
        await self._compensation.apply_board_follow(transform, observed)
        self._log(
            "agent",
            "board_align_applied",
            f"开局锚点对齐:平移 ({transform.dx_m * 1000.0:+.1f}, {transform.dy_m * 1000.0:+.1f})mm "
            f"旋转 {transform.rotation_deg:+.2f}°,inlier {transform.inlier_count};"
            "建议跑一轮验证模式确认对齐后精度",
        )
        return BoardAlignResult.ALIGNED

    # ─── 内部 ───

    def _apply_board_transform(self, transform: BoardTransform) -> None:
        """T_ 先验位置随 M 变换、框角按真实 Δθ 叠加后 mod 90 折叠(ADR 0011)。

        托盘基线同步随 M 传播(issue #1333):排除圆心从「CONFIRMED 关系 + 基线槽位」
        派生,板动即自动跟随——块坐在槽里随板平动粘连,基线不随 M 会让排除集指向
        旧位置、消歧防线错位(原 _placed_positions 传播语义,issue #331/ADR 0013)。
        错层滑动(块未随板)由全板观测的离群剔除检出,不走本路径。
        只能经 commit_board_follow 在补偿持久化成功后调用(提交顺序,issue #311)。
        施加数学归 BoardTransform 施加器单点(issue #388)。
        """
        tray_keys = [key for key in self._mapped if key.startswith("T_")]
        self._mapped.update(transform.apply_points({key: self._mapped[key] for key in tray_keys}))
        # 框角仅 T_ 槽位有建档：已建档槽随真实 Δθ 折叠更新,未建档槽不补写
        self._mapped_frame_angles.update(
            transform.apply_frame_angles(
                {key: self._mapped_frame_angles[key] for key in tray_keys if key in self._mapped_frame_angles}
            )
        )
        if self._tray_baseline is not None:
            self._tray_baseline = transform.apply_points(self._tray_baseline)
            self._tray_baseline_angles.update(
                transform.apply_frame_angles(
                    {key: angle for key, angle in self._tray_baseline_angles.items() if key in self._tray_baseline}
                )
            )
        # 基线 local→world 变换随 M 复合更新(与基线槽位传播同口径,#1380):
        # new = transform ∘ old——正向复合经 calibration.board.pose.compose 单点
        # (与 relative_transform 同处施加器单点,禁止 agent 侧复制复合数学);
        # 不变换则后续 classify 的 M 会以旧基准计算造成双重传播
        if self._tray_baseline_transform is not None:
            self._tray_baseline_transform = compose(transform, self._tray_baseline_transform)


__all__ = [
    "AssemblyWorkspace",
    "BlockOnBlockRelation",
    "BoardAbortReason",
    "BoardAdjudication",
    "BoardAlignResult",
    "BoardFollowAction",
    "BoardFollowTrigger",
    "ObservationCommitResult",
    "SlotState",
    "StepFailureRecord",
    "StepFailureStage",
    "StepRecoveryKind",
    "StepRecoveryRecord",
    "StepStats",
    "STEP_MAX_FAILURES",
    "WorkspaceObject",
]
