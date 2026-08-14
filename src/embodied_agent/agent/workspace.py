"""任务二工作区 aggregate(issue #311)。

台面模型(见 CONTEXT.md)的唯一 owner,统一拥有五类运行场景:

1. **开局建图**:record_mapping 写入建图先验(位置 + 可选框角建档);
2. **开局对齐**:align_at_game_start——建图后与补偿经验的板位姿锚点比对;
3. **局中单步支撑**:占用查询、就近排除集、先验查询、记录放置结果(成功/只占位)、新局重置;
4. **板跟随裁决**:三信号触发判定(follow_trigger)+ 全板观测裁决(follow_board),
   调用方只消费「继续/中止 + 目标槽位」,不驱动两阶段 interface;
5. **提交顺序**:commit_board_follow——补偿持久化成功后才发布内存先验;
   写盘失败两边一致停在旧世界,返回 False 由调用方走中止路径(无半同步)。

行为语义与原 WorldState/BoardPoseFollower 逐条对应(B 路线:重构不改行为)。
VisionService 只观测、不持有本状态;calibration/board_pose.py 保持内部纯数学 seam。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Literal

from embodied_agent.calibration.board_pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)
from embodied_agent.robot.pose import wrap_yaw_deviation_deg
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import TrayObject

if TYPE_CHECKING:
    from embodied_agent.calibration.compensation_session import PlacementCompensationService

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

_KIND_PREFIX = {"block": "B", "tray": "T"}


@dataclass(frozen=True)
class WorkspaceObject:
    """台面对象身份:种类 + 颜色(中文)。取代 "B_红"/"T_黄" 魔法字符串的外部流通。"""

    kind: Literal["block", "tray"]
    color: str  # 中文色(领域语言)

    @classmethod
    def block(cls, color: str) -> WorkspaceObject:
        return cls(kind="block", color=color)

    @classmethod
    def tray(cls, color: str) -> WorkspaceObject:
        return cls(kind="tray", color=color)

    @property
    def _key(self) -> str:
        return f"{_KIND_PREFIX[self.kind]}_{self.color}"

    @property
    def constellation_key(self) -> str:
        """英文缝键("T_RED" 式):constellation/补偿路由/样本落盘跨层契约的唯一生产者(issue #390)。

        与私有 _key(中文内部键)同形不同语;颜色经 to_en 归一(中/英输入均可,输出逐位稳定)。
        """
        return f"{_KIND_PREFIX[self.kind]}_{to_en(self.color)}"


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


class AssemblyWorkspace:
    """任务二工作区 aggregate。占用检查、消歧排除与建图先验的唯一事实来源。"""

    def __init__(
        self,
        compensation: PlacementCompensationService,
        log: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._compensation = compensation
        self._log = log or (lambda domain, event, message: None)
        # 已放置:方块色(中文) -> 托盘色(中文)
        self._placed: dict[str, str] = {}
        # 已放置方块的基坐标 (x, y)(就近排除集的圆心们)
        self._placed_positions: list[tuple[float, float]] = []
        # 已确认放置的 方块色 -> 托盘色（全板观测的仅中心观测点来源，ADR 0013）；
        # 复检 FAILED 的不记录（放置位置未知）
        self._placed_confirmed: dict[str, str] = {}
        # 建图先验:内部键 "B_红"/"T_黄" -> 平均基坐标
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
        self._placed.clear()
        self._placed_positions.clear()
        self._placed_confirmed.clear()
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
        """记录放置结果。confirmed=True 记位置;False 只记占用保护——

        复检 FAILED 的保护语义:目标位不再被后续步骤触碰,但不写入排除集
        (放置位置未知,写入即毒化「就近已放置排除」,2026-08-07 连锁失败实锤,issue #273)。
        """
        self._placed[block_color] = tray_color
        if confirmed:
            self._placed_positions.append(tray_base)
            self._placed_confirmed[block_color] = tray_color

    def is_tray_occupied(self, tray_color: str) -> bool:
        """目标托盘是否已被(自己)放置的方块占用。"""
        return tray_color in self._placed.values()

    def placement_of(self, block_color: str) -> str | None:
        """某方块放进了哪个托盘(中文色);未放置返回 None。"""
        return self._placed.get(block_color)

    def placed_exclusions(self) -> tuple[tuple[float, float], ...]:
        """就近排除集:已放置方块的基坐标(传给视觉做同色误检排除,issue #310 口径)。"""
        return tuple(self._placed_positions)

    def placed_blocks(self) -> tuple[tuple[str, str], ...]:
        """已确认放置的 (方块色, 托盘色) 清单(中文)——全板观测的仅中心观测点来源(ADR 0013)。"""
        return tuple(self._placed_confirmed.items())

    # ─── 场景 1:开局建图 ───

    def record_mapping(
        self, obj: WorkspaceObject, base_xy: tuple[float, float], *, frame_angle_deg: float | None = None
    ) -> None:
        """写入建图平均位置。框角建档可选(仅 T_ 槽位有意义)。"""
        self._mapped[obj._key] = base_xy
        if frame_angle_deg is None:
            self._mapped_frame_angles.pop(obj._key, None)
        else:
            self._mapped_frame_angles[obj._key] = frame_angle_deg

    def mapped_count(self) -> int:
        """建图先验条数(建图完成日志口径)。"""
        return len(self._mapped)

    def prior_positions(self, obj: WorkspaceObject) -> tuple[tuple[float, float], ...]:
        """先验位置清单(清单语义里程碑预留形状;现行实现恰为 0 或 1 个)。"""
        xy = self._mapped.get(obj._key)
        return (xy,) if xy is not None else ()

    def prior_frame_angle(self, obj: WorkspaceObject) -> float | None:
        """建图框角建档值(mod 90 折叠规范角,度);未建档返回 None。"""
        return self._mapped_frame_angles.get(obj._key)

    def tray_constellation(self) -> dict[str, SlotObservation]:
        """T_ 槽位建图先验 → constellation(英文键 SlotObservation,board_pose seam 口径)。"""
        constellation = {}
        for key, xy in self._mapped.items():
            if not key.startswith("T_"):
                continue
            constellation[WorkspaceObject.tray(key.removeprefix("T_")).constellation_key] = SlotObservation(
                x_m=xy[0], y_m=xy[1], frame_angle_deg=self._mapped_frame_angles.get(key)
            )
        return constellation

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
        self._placed_positions = transform.apply_point_list(self._placed_positions)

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
    "WorkspaceObject",
]
