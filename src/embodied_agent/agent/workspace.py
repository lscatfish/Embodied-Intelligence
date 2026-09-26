# SPDX-License-Identifier: Apache-2.0
"""任务二工作区 aggregate(issue #311)。

台面模型(见 CONTEXT.md)的唯一 owner,统一拥有五类运行场景:

1. **开局建图**:record_mapping 写入建图先验(位置 + 可选框角建档);
2. **开局对齐**:align_at_game_start——建图后与补偿经验的板位姿锚点比对;
3. **局中单步支撑**:占用查询、就近排除集、先验查询、记录放置结果(成功/只占位)、
   承载资格与叠放关系（工包 E，issue #1814：本局唯一放置表 PlacementRecord，
   取代 _placed/_placed_confirmed/_placed_positions 三份重复状态）、新局重置;
4. **板跟随裁决**:三信号触发判定(follow_trigger)+ 全板观测裁决(follow_board),
   调用方只消费「继续/中止 + 目标槽位」,不驱动两阶段 interface;
5. **提交顺序**:commit_board_follow——补偿持久化成功后才发布内存先验;
   写盘失败两边一致停在旧世界,返回 False 由调用方走中止路径(无半同步)。

行为语义与原 WorldState/BoardPoseFollower 逐条对应(B 路线:重构不改行为)。
VisionService 只观测、不持有本状态;calibration/board/pose.py 保持内部纯数学 seam。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Literal

from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)
from embodied_agent.vision.models import TrayObject
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.workspace_keys import constellation_key as _constellation_key

if TYPE_CHECKING:
    from embodied_agent.calibration.compensation.session import PlacementCompensationService

# 位置偏离触发阈值(米):沿用 #272 warning 阈值——槽位间距约 85mm,25mm 远在
# 半间距之下、检测噪声之上
_POSITION_TRIGGER_M = 0.025
# 框角跳变触发阈值(度):检测噪声 ~0.5° 之上、90° 折叠边界之内
_FRAME_ANGLE_TRIGGER_DEG = 3.0
# 裁决候选与预测槽位的匹配容差(米):检测噪声数 mm 之上、半槽间距之下
_FOLLOW_SELECT_TOLERANCE_M = 0.02
# 跟随显著性门槛:低于它的 M 视为检测噪声,不写补偿/审计(先验已足够准)
_FOLLOW_SIGNIFICANT_M = 0.025
_FOLLOW_SIGNIFICANT_DEG = 3.0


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
    """局中跟随触发信号词(三信号 + 搜索恢复)。字面量即日志文本,逐位不动。"""

    AMBIGUITY = "ambiguity"
    POSITION_DEVIATION = "position_deviation"
    FRAME_ANGLE_JUMP = "frame_angle_jump"
    SEARCH_RECOVERY = "search_recovery"


class BoardAbortReason(StrEnum):
    """跟随裁决中止原因词(播报映射 _ABORT_REASON_TEXT 的键)。字面量即日志/断言文本,逐位不动。"""

    MISIDENTIFICATION = "misidentification"
    UNRECONSTRUCTABLE = "unreconstructable"
    NO_PRIOR = "no_prior"
    PERSIST_FAILED = "persist_failed"


@dataclass(frozen=True)
class BoardAdjudication:
    """一次局中跟随裁决的结果。tray 为裁决后目标托盘对象(FOLLOW 时必有)。"""

    action: BoardFollowAction
    tray: TrayObject | None = None
    transform: BoardTransform | None = None
    reason: BoardAbortReason | None = None


@dataclass(frozen=True)
class PlacementRecord:
    """一次放置的关系记录（工包 E，issue #1814；颜色中文、坐标米）。

    本局唯一放置表（按源块色索引）的行类型：

    - ``target_kind="tray"``：源块入槽（``target_color`` = 槽色）；
    - ``target_kind="block"``：源块叠放到承载块（``target_color`` = 承载块色，
      ``base_tray_color`` = 承载块所在槽色）。

    两级确认语义（同色入槽旧 INDETERMINATE 不能冒充承载验证的落点）：

    - ``xy_m`` 非 None = 位置可信（写入就近排除集/板观测锚点）；
    - ``verified`` = 承载级验证（S+H 表面证据经 confirm_support 提交，
      support_for_color 只认这一级）；
    - ``attempted`` = 释放尝试即占用（复检失败不得当空位重放）。
    """

    block_color: str
    target_kind: Literal["tray", "block"]
    target_color: str
    base_tray_color: str
    xy_m: tuple[float, float] | None
    verified: bool
    attempted: bool


class AssemblyWorkspace:
    """任务二工作区 aggregate。占用检查、消歧排除与建图先验的唯一事实来源。"""

    def __init__(
        self,
        compensation: PlacementCompensationService,
        log: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._compensation = compensation
        self._log = log or (lambda domain, event, message: None)
        # 本局唯一放置表（工包 E，issue #1814）：源块色（中文）→ PlacementRecord。
        # 取代旧 _placed/_placed_confirmed/_placed_positions 三份重复状态——
        # 占用/排除/锚点/承载资格全部从本表派生；attempted 即占用（释放尝试
        # 不得当空位重放），verified 只由 confirm_support（S+H 表面证据）升级
        self._records: dict[str, PlacementRecord] = {}
        # 建图先验:英文缝键 "T_RED" 式(WorkspaceObject.constellation_key) -> 平均基坐标
        self._mapped: dict[str, tuple[float, float]] = {}
        # 建图框角建档(issue #273):仅 T_ 槽位(刚性整板)记录,纯旋转移动的触发信号;
        # B_ 块每局随机摆放,角度无建档意义
        self._mapped_frame_angles: dict[str, float] = {}
        # 首选观察位(issue #341,ADR 0014):视觉搜索成功后记录的本局首选站位,
        # "source"/"target" -> (示教点位, 标定属主);只活本局内存,不落盘
        self._preferred_stations: dict[str, tuple[str, str]] = {}

    # ─── 场景 3:局中单步支撑 ───

    def reset_game(self) -> None:
        """清空(新一局装配开始前调用)。"""
        self._records.clear()
        self._mapped.clear()
        self._mapped_frame_angles.clear()
        self._preferred_stations.clear()

    def set_preferred_station(self, area: Literal["source", "target"], station: tuple[str, str]) -> None:
        """记录本区首选观察位(示教点位, 标定属主)——视觉搜索成功后调用(issue #341)。"""
        self._preferred_stations[area] = station

    def preferred_station(self, area: Literal["source", "target"]) -> tuple[str, str] | None:
        """本区首选观察位;未设置返回 None(调用方回落主观察位,行为与旧版一致)。"""
        return self._preferred_stations.get(area)

    def record_placement(
        self, block_color: str, tray_color: str, tray_base: tuple[float, float], *, confirmed: bool
    ) -> None:
        """记录入槽放置结果（公开语义保留，内部写本局放置表）。confirmed=True 记位置;False 只记占用保护——

        复检 FAILED 的保护语义:目标位不再被后续步骤触碰,但不写入排除集
        (放置位置未知,写入即毒化「就近已放置排除」,2026-08-07 连锁失败实锤,issue #273)。
        """
        self._records[block_color] = PlacementRecord(
            block_color=block_color,
            target_kind="tray",
            target_color=tray_color,
            base_tray_color=tray_color,
            xy_m=tray_base if confirmed else None,
            verified=False,
            attempted=True,
        )

    def record_stack(
        self, block_color: str, support_color: str, position: tuple[float, float], *, confirmed: bool
    ) -> None:
        """记录叠放关系（工包 E，issue #1814）：attempted 即占用承载，confirmed 才记位置。

        base_tray_color 从承载块的入槽记录派生（承载必须先有已验证槽关系，
        序列预检保证；查不到即数据链断裂，显式报错不静默编造）。
        """
        support = self._records.get(support_color)
        if support is None or support.target_kind != "tray":
            raise ValueError(f"承载块 {support_color} 无入槽记录，无法登记叠放关系")
        self._records[block_color] = PlacementRecord(
            block_color=block_color,
            target_kind="block",
            target_color=support_color,
            base_tray_color=support.target_color,
            xy_m=position if confirmed else None,
            verified=False,
            attempted=True,
        )

    def confirm_support(self, color: str, position: tuple[float, float]) -> None:
        """提交承载资格（工包 E，issue #1814）：S+H 表面证据通过后升级槽关系。

        同色入槽旧 INDETERMINATE 不能冒充验证——support_for_color 只认本入口
        升级过的记录；position 为承载现拍位置（比建图槽位新，随表刷新）。
        """
        record = self._records.get(color)
        if record is None or record.target_kind != "tray":
            raise ValueError(f"{color} 无入槽记录，无法确认承载资格")
        self._records[color] = PlacementRecord(
            block_color=color,
            target_kind="tray",
            target_color=record.target_color,
            base_tray_color=record.base_tray_color,
            xy_m=position,
            verified=True,
            attempted=True,
        )

    def support_for_color(self, color: str) -> PlacementRecord | None:
        """承载资格查询（工包 E）：仅返回已验证（confirm_support 过）的 tray 关系。"""
        record = self._records.get(color)
        if record is not None and record.target_kind == "tray" and record.verified:
            return record
        return None

    def placement_record_for_support(self, color: str) -> PlacementRecord | None:
        """承载记录查询（#1947 物理裁决路径）：不要求 verified——承载步复测
        误报失败时记录在场但未验证，由承载定位现拍（hint 择近）裁决物理在位；
        仅要求入槽记录存在（target_kind=tray），无记录才是真未放置。"""
        record = self._records.get(color)
        if record is not None and record.target_kind == "tray":
            return record
        return None

    def is_support_occupied(self, color: str) -> bool:
        """承载块顶是否已被叠放占用（attempted 即占用，复检失败不得当空位重放）。"""
        return any(record.target_kind == "block" and record.target_color == color for record in self._records.values())

    def is_block_consumed(self, color: str) -> bool:
        """源块是否已在本局实际使用（放置记录在场即消耗，与步骤结果共同判定）。"""
        return color in self._records

    def support_hint(self, color: str) -> tuple[float, float] | None:
        """承载块的当前已知位置（入槽记录位置，随板跟随更新）；未知返回 None。

        attempted-only 记录（复测失败保护，xy_m=None）回退该块槽位的建档先验
        （#1947）：承载定位物理裁决仍需绝对坐标消歧（源区同色块按距离排除），
        槽建档先验即承载块所在槽的位置。"""
        record = self._records.get(color)
        if record is not None and record.target_kind == "tray":
            if record.xy_m is not None:
                return record.xy_m
            priors = self.prior_positions(WorkspaceObject.tray(record.target_color))
            return priors[0] if priors else None
        return None

    def is_tray_occupied(self, tray_color: str) -> bool:
        """目标托盘是否已被(自己)放置的方块占用。"""
        return any(
            record.target_kind == "tray" and record.target_color == tray_color for record in self._records.values()
        )

    def placement_of(self, block_color: str) -> str | None:
        """某方块放进了哪个托盘(中文色);未放置/叠放到块上返回 None。"""
        record = self._records.get(block_color)
        if record is not None and record.target_kind == "tray":
            return record.target_color
        return None

    def placed_exclusions(self) -> tuple[tuple[float, float], ...]:
        """就近排除集:已放置方块的基坐标(传给视觉做同色误检排除,issue #310 口径)。

        只含位置可信（xy_m 非 None）的记录——复检 FAILED 的不记位置(毒化教训,issue #273)。
        """
        return tuple(record.xy_m for record in self._records.values() if record.xy_m is not None)

    def placed_blocks(self) -> tuple[tuple[str, str], ...]:
        """已确认放置的 (方块色, 托盘色) 清单(中文)——全板观测的仅中心观测点来源(ADR 0013)。

        工包 E：排除已被上层占用的底层（顶面被遮挡，SUPPORT_BLOCK 层判别不可见，
        不得再当板锚点）。
        """
        return tuple(
            (record.block_color, record.target_color)
            for record in self._records.values()
            if record.target_kind == "tray"
            and record.xy_m is not None
            and not self.is_support_occupied(record.block_color)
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
        self, target_color: str, tray_xy: tuple[float, float], tray_angle: float, *, available_count: int
    ) -> BoardFollowTrigger | None:
        """三信号判定:同色多候选歧义 / 位置偏离先验 / 框角跳变。无信号返回 None。"""
        target = WorkspaceObject.tray(target_color)
        if available_count > 1:
            return BoardFollowTrigger.AMBIGUITY
        priors = self.prior_positions(target)
        if priors:
            hint = priors[0]
            if math.hypot(tray_xy[0] - hint[0], tray_xy[1] - hint[1]) > _POSITION_TRIGGER_M:
                return BoardFollowTrigger.POSITION_DEVIATION
        prior_angle = self.prior_frame_angle(target)
        if prior_angle is not None:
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
            # 所见优先（ADR 0030-4/5）：无建图先验不再否决所见——全板变换已重建、
            # 唯一所见候选即采信为该槽（2026-09-24 实机紫槽经搜索找到却因无先验
            # 被中止的反例终结）；多候选无从裁决才诚实跳过（不停机）
            if len(candidates) == 1:
                self._log(
                    "agent",
                    "board_follow_trust_observed",
                    f"{target_color} 无建图先验,全板变换在案,唯一所见候选采信为该槽",
                )
                return BoardAdjudication(action=BoardFollowAction.FOLLOW, tray=candidates[0], transform=transform)
            self._log("agent", "board_follow_abort", f"{target_color} 无建图先验且多候选,无法裁决候选身份,跳过该步")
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

        if self._is_significant(transform):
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
                f"触发 {trigger} 经全板观测裁决:M 低于显著性门槛(平移 "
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
        return True

    # ─── 场景 2:开局对齐 ───

    async def align_at_game_start(self) -> BoardAlignResult:
        """开局建图后与板位姿锚点对齐(纯比对计算,不动内存先验——建图已是新板位姿)。"""
        observed = self.tray_constellation()
        if len(observed) < 2:
            # 两点即唯一确定刚体变换(#1889 手性论证),单槽旋转角自由才跳过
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
        if not self._is_significant(transform):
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

        已放置块的同色排除圆心同步随 M 变换（issue #331，ADR 0013）：块坐在槽里随板
        平动粘连，排除集不随 M 会指向旧位置、消歧防线错位。错层滑动（块未随板）由
        全板观测的离群剔除检出，不走本路径。
        只能经 commit_board_follow 在补偿持久化成功后调用(提交顺序,issue #311)。
        施加数学归 BoardTransform 施加器单点（issue #388）。
        """
        tray_keys = [key for key in self._mapped if key.startswith("T_")]
        self._mapped.update(transform.apply_points({key: self._mapped[key] for key in tray_keys}))
        # 框角仅 T_ 槽位有建档：已建档槽随真实 Δθ 折叠更新,未建档槽不补写
        self._mapped_frame_angles.update(
            transform.apply_frame_angles(
                {key: self._mapped_frame_angles[key] for key in tray_keys if key in self._mapped_frame_angles}
            )
        )
        # 已放块位置随 M 变换（issue #331，ADR 0013；工包 E 起含承载现拍位置——
        # 记录与 support_hint 同表同源，板跟随后承载解析 hint 自动跟随）
        positioned = {color: record.xy_m for color, record in self._records.items() if record.xy_m is not None}
        for color, xy in zip(positioned, transform.apply_point_list(list(positioned.values())), strict=True):
            record = self._records[color]
            self._records[color] = PlacementRecord(
                block_color=record.block_color,
                target_kind=record.target_kind,
                target_color=record.target_color,
                base_tray_color=record.base_tray_color,
                xy_m=xy,
                verified=record.verified,
                attempted=record.attempted,
            )

    @staticmethod
    def _is_significant(transform: BoardTransform) -> bool:
        return (
            math.hypot(transform.dx_m, transform.dy_m) > _FOLLOW_SIGNIFICANT_M
            or abs(transform.rotation_deg) > _FOLLOW_SIGNIFICANT_DEG
        )


__all__ = [
    "AssemblyWorkspace",
    "BoardAbortReason",
    "BoardAdjudication",
    "BoardAlignResult",
    "BoardFollowAction",
    "BoardFollowTrigger",
    "PlacementRecord",
    "WorkspaceObject",
]
