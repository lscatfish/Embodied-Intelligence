# SPDX-License-Identifier: Apache-2.0
"""放置自动补偿校正会话：六块双模式（学习/验证）闭环（issue #265）。

一轮 = 6 块全放（随机块→托盘双射），每放一块回目标观察位复检：
- 学习模式：世界偏差反旋到最终工具朝向系，递进共享工具推压与独立 yaw，下一块立即生效；
- 验证模式：经验冻结，只出偏差报告（逐块 <0.4mm 且均值 <0.3mm 为验收线）。
轮间暂停等人工把块摆回源区。生产装配只读消费 `correction_snapshot()` 完整快照。

yaw 误差口径（issue #268）：块-框相对角 = 复检块角 − 放前现测的托盘框角（底板层规范角，
托盘不动故跨复检有效）。旧口径「复检角 − 抓取角」是搬运旋转（含故意执行的转正动作），
仅作诊断量监控搬运滑移，不进反馈回路。

会话严格守卫（issue #272，人工在场场景宁可停绝不猜）：
- 同色多候选 → 歧义即失败（场上疑似残留块/异物，提示清场）；
- 本会话已放入槽位的同色块 → 会话内排除集排除，不计歧义（issue #291，恢复 #285 回归丢掉的语义）；
- 托盘位置容差：会话内首测建档，后续候选偏差超限显式失败（残留块误识别防线）；
- 框角一致性：框角相对该托盘上轮跳变超阈值 → 检测伪影或板动，先裁决板跟随；
几何疑似防线（issue #547 闸①②）：框角疑似或本块发生过板跟随的样本 yaw/XY 整体拒学
（残差含几何污染而非工具误差）；跟随成功后守卫基准观测优先重建，下一块即恢复学习。
"""

from __future__ import annotations

import asyncio
import math
import random
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable

from embodied_agent.atomic_io import write_text_atomic
from embodied_agent.calibration.board.observation import observe_board
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation, estimate_board_transform
from embodied_agent.calibration.compensation.core import (
    frame_yaw_error_deg,
    grip_angle_regression,
    transport_rotation_deg,
)
from embodied_agent.calibration.compensation.experience import CompensationExperience
from embodied_agent.calibration.compensation.models import (
    ActualMeasurement,
    CommandedTarget,
    CompensationSample,
    ExecutedPlacement,
    PlacementDeviation,
    ToolPushIncrement,
    YawChain,
)
from embodied_agent.calibration.compensation.report import (
    _std,
    build_session_view,
    format_mapping,
    render_session_report,
    report_sample_row,
)
from embodied_agent.calibration.compensation.sequence import (
    COMPENSATION_SEQUENCE,
    BoardBaselineStep,
    CompensationStepDeps,
    RoundStep,
)
from embodied_agent.calibration.compensation.store import ExperienceState, PlacementCompensationStore
from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.motion.optical_centering import CenteredMeasurement
from embodied_agent.robot.motion_hub import MotionBusyError, MotionControlHub
from robot_protocol.colors import TRAY_COLORS_EN, to_en
from robot_protocol.compensation_math import PlaceHeadingFrame, ToolPushCorrection
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS
from robot_protocol.workspace_keys import constellation_key

SOURCE_WAYPOINT = SOURCE_AREA_OBS
TARGET_WAYPOINT = TARGET_AREA_OBS
DEFAULT_ROUNDS = 3
# 缺省补偿双射取托盘六色（#1812 裁决：托盘补偿域 = TRAY_COLORS_EN 派生，
# 不随九色词表扩成九块双射；正式装配只放六槽色）
DEFAULT_COLORS = tuple(TRAY_COLORS_EN)
VERIFY_PER_BLOCK_LIMIT_MM = 0.4
VERIFY_MEAN_LIMIT_MM = 0.3
MIN_ACCEPTED_SAMPLES = 4
LARGE_RESIDUAL_MM = 3.0
# 块-框 yaw 误差的学习上限：真值天然只有几度，超限视为检测伪影，只学 XY 不学 yaw
YAW_LEARN_LIMIT_DEG = 10.0
# 托盘位置容差守卫（issue #272）：会话内首测建档，后续候选偏差超限显式失败——
# 残留同色块被误识别为托盘的防线（2026-08-07 实锤：89mm 外残留块曾被无条件接受）。
# 槽位间距约 85mm，15mm 远在半间距之下、检测噪声（毫米级）之上。
TRAY_POSITION_TOLERANCE_M = 0.015
# 框角一致性守卫（issue #272）：会话内托盘物理不动，框角跳变超阈值即检测伪影，
# 该样本 yaw 拒学（XY 照学），框角基准保持旧值不被污染
FRAME_ANGLE_GUARD_DEG = 1.5
# 板跟随用于亚毫米补偿时的最大拟合 RMS；点数满足但几何质量不足仍须停
BOARD_FOLLOW_MAX_RMS_RESIDUAL_M = 0.005
# 落槽前 yaw 一致性守卫（issue #656）：重测框角与板 yaw 通道（跟随累计转角 wrap90）
# 折叠差超限 = 放置 yaw 与槽位实际朝向不符（首次跟随前的板动/yaw 通道关闭），
# 显式失败不硬放——90° 折叠 + 正方形双解（180° 歧义）下不猜修正量；
# 8° 对齐板变换的框角交叉验证阈值（_FRAME_CROSSCHECK_DEG）
PLACE_YAW_GUARD_DEG = 8.0
# 验证 verdict 页内留存条数上限（A/B 对比用，仅内存，重启即失）
VERDICT_HISTORY_LIMIT = 6


class CompensationStage(Enum):
    IDLE = "idle"
    RUNNING = "running"
    WAITING_RESET = "waiting_reset"
    COMPLETE = "complete"
    RECOVERY_REQUIRED = "recovery_required"


class CompensationSessionError(RuntimeError):
    """补偿会话可展示业务错误。"""

    def __init__(self, detail: str, *, status_code: int = 400, reason: str = "invalid_operation") -> None:
        self.detail = detail
        self.status_code = status_code
        self.reason = reason
        super().__init__(detail)


@dataclass(frozen=True)
class PlacementCompensationSnapshot:
    """一次放置读取的补偿快照：共享学习 yaw、板安全 yaw 与工具朝向系 XY 分离。"""

    learned_yaw_deg: float = 0.0
    board_yaw_deg: float = 0.0
    tool_push_correction: ToolPushCorrection = field(default_factory=ToolPushCorrection)


@dataclass
class CompensationSession:
    """补偿会话状态值对象（issue #423 收编）：进程字段 + 会话数据/守卫基准/采集指纹单入口。

    服务对会话的全部读写经此对象；start/预检回滚/resolve_recovery/dismiss 为整体替换，
    随手清零即新会话初值。跨会话的页内留存（last_report/verdict_history）不在此处——
    它们跨越 dismiss 边界存活，归服务侧持有。

    同步约束内聚为方法（不再是调用方纪律）：
    - ``bootstrap_board_baseline``：开局建档（锚点 → 位置/框角守卫基准一次就位）；
    - ``apply_board_transform``：板跟随四件套被同一 M 变换整体更新；
    - ``record_placement``/``clear_placements``：session_placed 与 session_placed_map 同写同清。
    """

    stage: CompensationStage = CompensationStage.IDLE
    mode: str = "learn"
    rounds_total: int = DEFAULT_ROUNDS
    round_index: int = 0
    held: bool = False
    mapping: dict[str, str] = field(default_factory=dict)
    block_colors: tuple[str, ...] = ()
    tray_colors: tuple[str, ...] = ()
    session_dir: str | None = None
    error: str | None = None
    # 会话期随机错排状态（issue #783 收敛入值对象，补 #423 显式化遗漏）：start 注入
    # seed，__post_init__ 派生 rng；随会话对象整体替换消亡（dismiss/resolve_recovery/
    # 预检回滚即弃），不再由服务侧每 start 新建、teardown 手工清
    seed: int | None = None
    rng: random.Random = field(init=False, repr=False, compare=False)
    # ── 会话数据（start 整体替换即清空） ──
    samples: list[CompensationSample] = field(default_factory=list)
    round_mappings: list[dict[str, str]] = field(default_factory=list)
    # 会话严格守卫的会话级基准（issue #272）
    tray_references: dict[str, tuple[float, float]] = field(default_factory=dict)
    tray_frame_angles: dict[str, float] = field(default_factory=dict)
    # 会话内同色排除集（issue #291）：已放置落点 + 已放置块色→托盘键（同写同清）
    session_placed: list[tuple[float, float]] = field(default_factory=list)
    session_placed_map: dict[str, str] = field(default_factory=dict)
    # 板位姿锚点建档（issue #273）：会话内测得的六槽 constellation，完成时落盘
    anchor_slots: dict[str, SlotObservation] = field(default_factory=dict)
    # 会话采集指纹（start 锁定）：学习入账的绑定值——会话期间标定漂移不改变已入账
    # 经验绑定的指纹（与 set_layers「指纹沿用经验采集时绑定值」同口径）；区别于服务侧
    # _fingerprints（refresh_state 维护的"当前标定指纹"，失效链判定与页面展示用）
    session_fingerprints: dict[str, str] = field(default_factory=dict)
    # 上一轮有效样本统计（0 样本轮醒目告警用，issue #277）与最近一次验证 verdict
    last_round: dict[str, Any] | None = None
    last_verdict: dict[str, Any] | None = None

    def bootstrap_board_baseline(self, anchor_slots: dict[str, SlotObservation]) -> None:
        """开局全板观测建档：六槽锚点 + 位置/框角守卫基准由同一观测一次就位。"""
        self.anchor_slots = dict(anchor_slots)
        for key, slot in anchor_slots.items():
            self.tray_references[key] = (slot.x_m, slot.y_m)
            if slot.frame_angle_deg is not None:
                self.tray_frame_angles[key] = slot.frame_angle_deg

    def apply_board_transform(
        self,
        transform: BoardTransform,
        anchor: dict[str, SlotObservation] | None,
        *,
        observed: dict[str, SlotObservation] | None = None,
    ) -> None:
        """板跟随后：守卫基准、排除集与锚点被同一 M 变换整体更新（四件套约束）。

        施加数学归 BoardTransform 施加器单点（issue #388）；anchor 为 None 时
        经验侧无锚点可回填，会话锚点保持旧值（与旧实现一致）。
        observed 给出时守卫基准（位置/框角）观测优先（issue #547 闸②）：跟随成功
        意味着该次全板观测已通过几何裁决，基准采用新鲜观测——否则框角测量在板
        旋转后的系统性偏移会让守卫基准永久卡住（旧基准永不被更新、块块误报），
        yaw 学习事实停摆。缺测槽（被已放块遮挡）仍由 M 传播；仅中心观测
        （frame_angle_deg=None）只接管位置、框角保持传播值。
        """
        self.session_placed = transform.apply_point_list(self.session_placed)
        if observed is None:
            self.tray_references = transform.apply_points(self.tray_references)
            self.tray_frame_angles = transform.apply_frame_angles(self.tray_frame_angles)
        else:
            references = transform.apply_points(self.tray_references)
            frame_angles = transform.apply_frame_angles(self.tray_frame_angles)
            for key, slot in observed.items():
                references[key] = (slot.x_m, slot.y_m)
                if slot.frame_angle_deg is not None:
                    frame_angles[key] = slot.frame_angle_deg
            self.tray_references = references
            self.tray_frame_angles = frame_angles
        if anchor is not None:
            self.anchor_slots = dict(anchor)

    def record_placement(self, block_color: str, tray_key: str, point: tuple[float, float]) -> None:
        """落点同写两处：同色排除集 + 全板观测的已放块清单。"""
        self.session_placed.append(point)
        self.session_placed_map[block_color] = tray_key

    def record_placed_marker(self, block_color: str, tray_key: str, point: tuple[float, float]) -> None:
        """登记成功复检后的已放块中心，作为托盘刚体运动的被动标记。

        方块放置残差是该标记相对槽中心的固定偏置，不能丢回理论槽中心；
        位置只取块中心，但框角沿用该槽既有建档值——已放块本身不给角度观测，
        板静止时槽框角也不随放块改变；整组锚点丢角度会让下一局开局对齐在
        无任何双侧框角对时落入锁平移先验，真扭转（实测 63.56°）直接诚实
        拒绝、经验作废（2026-09-27 实机六局数值分析 §6.1：该扭转全相似解
        RMS 0.47mm 本可跟随）。板动时由局中跟随 apply_board_transform 整体
        重放锚点，不经过本方法。
        """
        previous = self.anchor_slots.get(tray_key)
        frame_angle = previous.frame_angle_deg if previous is not None else None
        self.anchor_slots[tray_key] = SlotObservation(x_m=point[0], y_m=point[1], frame_angle_deg=frame_angle)
        self.tray_references[tray_key] = point
        self.session_placed_map[block_color] = tray_key
        if self.session_placed:
            self.session_placed[-1] = point

    def clear_placements(self) -> None:
        """轮间人工摆回（issue #291）：场上无残留，两份已放置记录一并清空。"""
        self.session_placed = []
        self.session_placed_map = {}

    def __post_init__(self) -> None:
        """派生会话期 RNG（issue #783）：seed 为 None 时按系统熵初始化（默认构造语义不变）。"""
        self.rng = random.Random(self.seed)


def _session_colors(session: CompensationSession) -> list[str]:
    """会话在用的槽/块英文色去重（保序，与锚点键口径一致，issue #783 提纯）。"""
    return list(dict.fromkeys([*session.tray_colors, *session.block_colors]))


def _session_placed_list(session: CompensationSession) -> list[tuple[str, str]]:
    """已放块清单推导（block_color, tray_key 去 "T_" 前缀，issue #783 提纯）：
    复检失败也计入——观测方以仅中心顶替其缺测槽位。"""
    return [(block_color, tray_key.removeprefix("T_")) for block_color, tray_key in session.session_placed_map.items()]


async def observe_board_in_session(
    *,
    session: CompensationSession,
    robot,
    vision,
) -> dict[str, SlotObservation]:
    """会话内全板观测（ADR 0013，issue #781 提为模块级公开函数）：空槽带框角；
    本轮已放块仅中心进 constellation。

    编排本体在 calibration/board/observation.py（issue #388 单点化）；会话差异面
    在此注入：颜色集取会话在用的槽/块英文色去重（与锚点键口径一致）、
    waypoint 固定 TARGET_WAYPOINT、先验查询走会话锚点、已放块清单取
    session_placed_map（复检失败也计入）、无证据 stage 包装。
    """

    def _anchor_prior(slot_key: str) -> tuple[float, float] | None:
        """槽键（"T_<EN>"）→ 会话锚点先验 (x, y)；无锚点返回 None（观测方取首个候选）。"""
        slot = session.anchor_slots.get(slot_key)
        return None if slot is None else (slot.x_m, slot.y_m)

    observation = await observe_board(
        robot=robot,
        vision=vision,
        colors=_session_colors(session),
        waypoint=TARGET_WAYPOINT,
        slot_prior=_anchor_prior,
        placed=_session_placed_list(session),
    )
    return observation.pool


# ─── 单块放置流程协作者（issue #783）：_place_one 巨型方法拆六子阶段单点实现。
# 照 homography SweepPointScanner / placement
# run_automatic_flow 既存范式：协作者持依赖束注入 I/O 入口与回调，方法经显式
# session 参数读写会话值对象；中间数据经私有视图对象显式传递，不再由服务方法
# 直读写 7+ 个私有会话字段。


def _fail_sample(
    session: CompensationSession,
    sample: CompensationSample,
    reason: str,
    code: str,
    *,
    log: Callable[[str, str], None],
) -> CompensationSample:
    """失败样本落盘 + 审计日志（原服务 ``_fail_sample``，issue #783 提为模块级函数）。"""
    failed = replace(sample, status="failed", fail_reason=reason, fail_code=code, accepted=False)
    session.samples.append(failed)
    log("compensation_sample_failed", f"轮{session.round_index} {failed.block_color}→{failed.tray_color}: {reason}")
    return failed


@dataclass(frozen=True)
class PlaceBlockDeps:
    """单块放置流程依赖束（issue #783）：六子阶段共用的 I/O 入口与回调注入。

    服务私有状态（marker 持久化、板跟随裁决、经验管家、运动快照、日志）经回调
    注入；协作者零服务私有状态（与 placement ``run_automatic_flow`` 的 deps 束同族）。
    """

    robot: Any  # RobotService（位姿 I/O、放置目标合成）
    vision: Any  # VisionService（消歧/复检测量、build_pick_target/build_place_target）
    store: PlacementCompensationStore  # 证据帧拷贝
    config: AppConfig  # grip_press_m 下压量
    measurement: CenteredMeasurement | None  # 归中双拍入口（None = 未接线单拍）
    experience: CompensationExperience  # 学习入账管家（issue #308 唯一入口）
    get_motion: Callable[[], Any]  # 会话运动快照（start 建立的任务 motion）
    correction_snapshot: Callable[[str | None], PlacementCompensationSnapshot]  # 板 yaw 通道守卫
    try_session_board_follow: Callable[[str], Awaitable[bool]]  # 守卫触发板跟随裁决
    persist_marker: Callable[[], Awaitable[None]]  # 会话恢复标记写盘（服务闭包）
    log: Callable[[str, str], None]  # (action, message) 日志回调
    tray_search_stations: Callable[[], list[str]] | None = None  # 目标区站位名清单（主位失检换位重试；None = 未接线）


@dataclass(frozen=True)
class _TrayGuard:
    """找槽守卫子阶段产出（视图对象）：选中槽观测与守卫裁决元数据。"""

    tray: Any
    follow_attempted: bool
    followed: bool
    fail_reason: str | None
    fail_code: str | None


@dataclass(frozen=True)
class _Recheck:
    """复检子阶段产出（视图对象）。"""

    actual: Any
    image: str | None
    fail_reason: str | None
    fail_code: str | None


@dataclass(frozen=True)
class _Deviation:
    """偏差结算子阶段产出（视图对象）：残差/守卫判定 + 落盘样本件。"""

    dx: float
    dy: float
    yaw_err: float
    transport: float
    frame_angle_suspect: bool
    followed: bool
    geometry_suspect: bool
    yaw_learnable: bool
    yaw_baseline_exempt: bool
    commanded: CommandedTarget
    executed: ExecutedPlacement
    actual: ActualMeasurement
    deviation: PlacementDeviation
    yaw_chain: YawChain


@dataclass(frozen=True)
class _Learning:
    """学习子阶段产出（视图对象）。"""

    accepted: bool
    tool_push_increment: ToolPushIncrement | None
    yaw_status: str | None


class PlaceBlockFlow:
    """单块放置流程协作者（issue #783，照 SweepPointScanner / PlaneSampleCollector 先例）。

    六子阶段（找槽守卫/板跟随/抓放/复检/偏差结算/学习）各自独立为方法；中间数据经
    私有视图对象（_TrayGuard/_Recheck/_Deviation/_Learning）显式传递，会话状态经
    显式 ``session`` 参数读写值对象——服务不再有直读写 7+ 个私有会话字段的巨型方法。
    """

    def __init__(self, *, deps: PlaceBlockDeps):
        self._deps = deps

    async def place_one(
        self, session: CompensationSession, *, block_color: str, tray_color: str
    ) -> CompensationSample | None:
        """单块全流程编排（原服务 ``_place_one``，issue #783）：六子阶段依序执行。

        失败经 ``_fail_sample`` 落 failed 样本并返回 None；未预期异常照旧上抛
        （服务上游 ``_abort`` 收尾），不在协作者内兜底。
        """
        tray_key = constellation_key("tray", tray_color)
        sample = CompensationSample(
            round=session.round_index,
            block_color=block_color,
            tray_color=tray_color,
            tray_key=tray_key,
            mode=session.mode,
            status="ok",
            timestamp=datetime.now().isoformat(),
        )
        try:
            # 1. 目标区现测托盘 + 守卫（含板跟随裁决，ADR 0013）
            guard = await self._find_tray_and_guard(session, tray_color=tray_color, tray_key=tray_key)
            if guard.fail_code is not None:
                _fail_sample(session, sample, guard.fail_reason, guard.fail_code, log=self._log)
                return None
            tray = guard.tray
            # 2. 源区定位块（生产同款消歧管线；抓取角 = 规范角）
            block = await self._locate_block(block_color=block_color)
            if block is None:
                _fail_sample(session, sample, f"源区未检出 {block_color} 方块", "block_not_found", log=self._log)
                return None
            sample = replace(sample, pick_angle_deg=block.angle)
            # 3. 抓取 → 放置（三层串联由 place_at(tray_key=...) 内部生效；指令位姿同口径记录）
            commanded_pose, executed_pose = await self._pick_and_place(
                session, block_color=block_color, block=block, tray=tray, tray_key=tray_key
            )
            # 4. 复检（issue #310 生产同一测量 + 归中双拍 issue #673）
            recheck = await self._recheck_placement(session, block_color=block_color, tray_color=tray_color, tray=tray)
            if recheck.image is not None:
                sample = replace(sample, image=recheck.image)
            if recheck.fail_code is not None:
                _fail_sample(session, sample, recheck.fail_reason, recheck.fail_code, log=self._log)
                return None
            actual = recheck.actual
            # 5. 偏差结算 + 框角/几何守卫判定（学习前置）
            dev = await self._settle_deviation(
                session,
                block_color=block_color,
                tray_color=tray_color,
                tray_key=tray_key,
                block=block,
                tray=tray,
                actual=actual,
                commanded_pose=commanded_pose,
                executed_pose=executed_pose,
                followed=guard.followed,
            )
            session.record_placed_marker(block_color, tray_key, (actual.x, actual.y))
            sample = replace(
                sample,
                tray_angle_deg=tray.angle,
                commanded=dev.commanded,
                executed=dev.executed,
                actual=dev.actual,
                deviation=dev.deviation,
            )
            sample = replace(sample, yaw_chain=dev.yaw_chain)
            # 6. 学习：喂"应追加的修正增量"（实测残差的负值，积分进经验，issue #272）；
            # 几何疑似样本整体拒学（闸①）；yaw 超上限仅拒 yaw 通道；XY 增量另过幅值门（闸③）
            if session.mode == "learn":
                learning = await self._learn(
                    session, block_color=block_color, tray_color=tray_color, dev=dev, executed_pose=executed_pose
                )
                sample = replace(
                    sample,
                    accepted=learning.accepted,
                    tool_push_increment=learning.tool_push_increment,
                    yaw_status=learning.yaw_status,
                )
            else:
                sample = replace(sample, accepted=False)
            session.samples.append(sample)
            deviation = sample.deviation
            self._log(
                "compensation_sample",
                f"轮{session.round_index} {block_color}→{tray_color}: "
                f"({deviation.dx_mm:+.2f}, {deviation.dy_mm:+.2f})mm "
                f"块框 yaw {deviation.yaw_err_deg:+.2f}° "
                f"搬运旋转 {deviation.transport_rotation_deg:+.2f}°",
            )
            return sample
        except CompensationSessionError:
            raise
        except Exception as exc:
            _fail_sample(session, sample, f"抓放失败: {exc}", "pick_place_failed", log=self._log)
            raise CompensationSessionError(
                f"{block_color}→{tray_color} 抓放失败: {exc}", status_code=500, reason="pick_place_failed"
            ) from exc

    # ─── 六子阶段 ───

    async def _search_tray_at_stations(self, tray_color: str, *, exclude_near: list[tuple[float, float]]):
        """主位失检后逐站位换位重试（2026-09-27）：单拍 find_tray_detailed，命中即返回。

        站位清单经注入（组合根接 ObservationStationStore，含子站位）；主位
        （TARGET_WAYPOINT）调用前已试过故跳过；站位移动走 motion flow 的
        sample_target_prior（任意目标区站位动作，不直调 robot）；未示教点位
        抛 ValueError 即跳过（与建图站位过滤同语义）；全部失检返回 None 由
        既有 tray_not_found 路径接手。
        """
        provider = self._deps.tray_search_stations
        if provider is None:
            return None
        motion = self._deps.get_motion()
        for name in provider():
            if name == TARGET_WAYPOINT:
                continue
            try:
                await motion.sample_target_prior(name)
            except ValueError:
                continue
            pose = await self._deps.robot.get_pose()
            selection = await self._deps.vision.find_tray_detailed(
                tray_color, pose, waypoint=TARGET_WAYPOINT, exclude_near=exclude_near
            )
            if any(candidate for candidate in selection.candidates if not candidate.excluded):
                self._log("tray_station_found", f"{tray_color} 托盘在站位 {name} 检出（主位失检换位重试）")
                return selection
        return None

    async def _find_tray_and_guard(self, session, *, tray_color: str, tray_key: str) -> _TrayGuard:
        """子阶段 1：目标区现测托盘（生产同款：底板层 XY + 同色就近排除）+ 守卫（issue #272）。

        守卫触发先尝试一次会话内自动板跟随（ADR 0013：几何可信即跟随后续学，
        矛盾/不可重建才判失败），跟随成功后重测并按更新后基准重新裁决。
        """
        motion = self._deps.get_motion()
        await motion.move_to_target_observation()
        target_pose = await self._deps.robot.get_pose()
        follow_attempted = False
        followed = False  # 本块周期内发生过板跟随（issue #547 闸①：该块残差含几何污染，整体拒学）
        while True:
            # 会话内同色排除（issue #291/#310）：本会话放入槽位的同色块不是异物——
            # 错排映射下它必然躺在已放槽位里；排除点传给 VisionService 走同一条 20mm 就近排除。
            # 归中双拍（issue #673）：接线时粗拍定位 → 归中 → 精拍取槽位
            if self._deps.measurement is not None:
                tray_selection = await self._deps.measurement.find_tray(
                    tray_color, waypoint=TARGET_WAYPOINT, exclude_near=session.session_placed, motion=motion
                )
            else:
                tray_selection = await self._deps.vision.find_tray_detailed(
                    tray_color, target_pose, waypoint=TARGET_WAYPOINT, exclude_near=session.session_placed
                )
            available = [candidate for candidate in tray_selection.candidates if not candidate.excluded]
            if not available and not follow_attempted:
                # 主位失检换站位重试（2026-09-27 学习跳两块事故）：子站位与主位
                # 同等重要——主位拍不到不等于托盘不存在；板跟随重试前先遍历其余站位
                searched = await self._search_tray_at_stations(tray_color, exclude_near=session.session_placed)
                if searched is not None:
                    tray_selection = searched
                    available = [candidate for candidate in tray_selection.candidates if not candidate.excluded]
            tray = None
            fail_reason = None
            fail_code = None
            if not available:
                fail_reason, fail_code = f"目标区未检出 {tray_color} 托盘", "tray_not_found"
            elif len(available) > 1:
                # 同色多候选：板跟随后可按更新后的会话基准做几何裁决（候选必须落在
                # 基准容差内）；未跟随过或裁决不出 = 疑似残留块/异物，绝不猜
                reference = session.tray_references.get(tray_key)
                if follow_attempted and reference is not None:
                    candidate = min(
                        available,
                        key=lambda c: math.hypot(c.obj.x - reference[0], c.obj.y - reference[1]),
                    )
                    distance_mm = math.hypot(candidate.obj.x - reference[0], candidate.obj.y - reference[1]) * 1000.0
                    if distance_mm <= TRAY_POSITION_TOLERANCE_M * 1000.0:
                        tray = candidate.obj
                if tray is None:
                    fail_reason = (
                        f"目标区 {tray_color} 色检出 {len(available)} 个候选（疑似残留块未清或异物混入），"
                        "请人工清场后继续"
                    )
                    fail_code = "tray_ambiguous"
            else:
                tray = available[0].obj
            if tray is not None:
                # 托盘位置容差守卫：会话内首测建档，后续候选偏差超限先触发板跟随
                reference = session.tray_references.get(tray_key)
                if reference is None:
                    session.tray_references[tray_key] = (tray.x, tray.y)
                else:
                    drift_mm = math.hypot(tray.x - reference[0], tray.y - reference[1]) * 1000.0
                    if drift_mm > TRAY_POSITION_TOLERANCE_M * 1000.0:
                        fail_reason = (
                            f"{tray_color} 托盘选中位置偏离本会话首测 {drift_mm:.1f}mm"
                            f"（限 {TRAY_POSITION_TOLERANCE_M * 1000.0:.0f}mm，板位姿跟随裁决失败或被移动），"
                            "请人工确认现场后继续"
                        )
                        fail_code = "tray_position_anomaly"
                        tray = None
            if fail_code is None and tray is not None and tray.angle is not None:
                # 框角守卫必须在抓放前裁决：轮间托盘真实移动应先重建板基准，
                # 不能等本块放完后才把一个本可学习的样本判成几何污染。
                previous_frame_angle = session.tray_frame_angles.get(tray_key)
                if previous_frame_angle is not None:
                    frame_jump_deg = abs(wrap_yaw_deviation_deg(tray.angle - previous_frame_angle))
                    if frame_jump_deg > FRAME_ANGLE_GUARD_DEG:
                        fail_reason = (
                            f"{tray_color} 槽框角 {tray.angle:+.2f}° 相对会话基准 "
                            f"{previous_frame_angle:+.2f}° 跳变 {frame_jump_deg:.2f}°，"
                            "先尝试全板刚体重建"
                        )
                        fail_code = "frame_angle_jump"
                        tray = None
            if fail_code is None:
                break
            if follow_attempted or not await self._deps.try_session_board_follow(trigger=fail_code):
                return _TrayGuard(
                    tray=None,
                    follow_attempted=follow_attempted,
                    followed=followed,
                    fail_reason=fail_reason,
                    fail_code=fail_code,
                )
            follow_attempted = True
            # 这是抓放前的基准重建，不污染本块残差；只有放置周期内触发的
            # 跟随才由 ``followed`` 传入学习闸，拒绝当前样本。循环下一次
            # 会把新鲜槽角写入守卫基准，避免本块放置后重复命中旧角度。
        # 板位姿锚点建档（issue #273）：守卫通过后的槽位观测累积进 constellation。
        # 位置守卫触发路径（fail_code 已判，旧观测被丢弃过）：tray 是循环内的新鲜重测，
        # 必须采信——不可被经验侧 anchor（含旧板位传播值）覆盖（issue #656）
        if fail_code is not None or not followed:
            session.anchor_slots[tray_key] = SlotObservation(x_m=tray.x, y_m=tray.y, frame_angle_deg=tray.angle)
        if tray.angle is not None:
            session.tray_frame_angles[tray_key] = tray.angle
        # 落槽前 yaw 一致性守卫（issue #656）：板 yaw 通道（跟随累计转角 wrap90）已覆盖
        # 重测框角时直接落槽；覆盖不了 = 放置 yaw 与槽位实际朝向不符——显式失败不硬放
        # （90° 折叠 + 正方形双解下不猜修正量）。仅在板跟随已尝试后裁决——跟随尝试前
        # board_yaw 可能尚未接管新鲜转角，误拦可由跟随解决的问题
        if follow_attempted and tray.angle is not None:
            board_yaw_deg = self._deps.correction_snapshot(tray_key).board_yaw_deg
            yaw_gap_deg = abs(wrap_yaw_deviation_deg(tray.angle - board_yaw_deg))
            if yaw_gap_deg > PLACE_YAW_GUARD_DEG:
                return _TrayGuard(
                    tray=None,
                    follow_attempted=follow_attempted,
                    followed=followed,
                    fail_reason=(
                        f"{tray_color} 槽框角 {tray.angle:+.2f}° 与板 yaw 通道 {board_yaw_deg:+.2f}° "
                        f"折叠差 {yaw_gap_deg:.2f}°（限 {PLACE_YAW_GUARD_DEG:.0f}°）——放置 yaw 与槽位"
                        "实际朝向不符（板动未获几何裁决或 yaw 通道关闭），请人工确认板位姿后继续"
                    ),
                    fail_code="place_yaw_mismatch",
                )
        return _TrayGuard(
            tray=tray, follow_attempted=follow_attempted, followed=followed, fail_reason=None, fail_code=None
        )

    async def _locate_block(self, *, block_color: str):
        """子阶段 2：源区定位块（生产同款消歧管线；抓取角 = 规范角）。
        归中双拍（issue #673）：接线时粗拍定位 → 归中 → 精拍取块位与抓取角。
        返回块观测（含 angle）；未检出返回 None。"""
        motion = self._deps.get_motion()
        await motion.move_to_source_observation()
        if self._deps.measurement is not None:
            return (
                await self._deps.measurement.find_block(block_color, waypoint=SOURCE_WAYPOINT, motion=motion)
            ).selected
        source_pose = await self._deps.robot.get_pose()
        return await self._deps.vision.find_block(block_color, source_pose, waypoint=SOURCE_WAYPOINT)

    async def _pick_and_place(
        self, session: CompensationSession, *, block_color: str, block, tray, tray_key: str
    ) -> tuple[RobotPose, RobotPose]:
        """子阶段 3：抓取 → 放置（三层串联由 place_at(tray_key=...) 内部生效；指令位姿
        同口径记录）。返回 (指令放置位姿, 实测放置位姿)；会话 held/排除集经值对象方法内聚。"""
        # 抓放高度组装与生产装配步同一单点（issue #636→#637 收口）：全触摸链 z 语义
        # 由 VisionService.build_pick_target / build_place_target 组装，本会话零取数
        pick_target = self._deps.vision.build_pick_target(block, press_m=self._deps.config.grip_press_m)
        place_target = self._deps.vision.build_place_target(tray, press_m=self._deps.config.place_press_m)
        commanded_pose = self._deps.robot.compute_place_target_for_tray(place_target, tray_key)
        motion = self._deps.get_motion()
        session.held = True
        await self._deps.persist_marker()
        await motion.pick_block(pick_target)
        await motion.place_block(place_target, tray_key=tray_key)
        session.held = False
        await self._deps.persist_marker()
        # 实测放置位姿（ADR 0013 数据纪律）：放置动作完成后的 GETPOSE——学习入账的
        # 朝向与样本落盘以实测为准，命令与执行的跟踪差不进经验、只进样本证据
        executed_pose = await self._deps.robot.get_pose()
        # 同色排除集建档（issue #291）：托盘基坐标即本块落点（20mm 排除半径的圆心）
        session.record_placement(block_color, tray_key, self._deps.vision.base_position(tray))
        return commanded_pose, executed_pose

    async def _recheck_placement(self, session, *, block_color: str, tray_color: str, tray) -> _Recheck:
        """子阶段 4：落槽复检（issue #310 生产同一测量 + 归中双拍 issue #673）。
        框角不复检——冷色框像素级检出不稳定（issue #268 诊断），且托盘不动，
        放前现测框角即真值。产出经 _Recheck 视图对象返回。"""
        motion = self._deps.get_motion()
        await motion.reobserve_target()
        if self._deps.measurement is not None:
            measurement = await self._deps.measurement.measure_placement(
                block_color, waypoint=TARGET_WAYPOINT, expected_xy=(tray.x, tray.y), motion=motion
            )
        else:
            recheck_pose = await self._deps.robot.get_pose()
            measurement = await self._deps.vision.measure_placement(
                block_color, recheck_pose, waypoint=TARGET_WAYPOINT, expected_xy=(tray.x, tray.y)
            )
        image = None
        if measurement.image_path is not None:
            image = await asyncio.to_thread(
                self._deps.store.copy_image,
                Path(session.session_dir),
                measurement.image_path,
                f"r{session.round_index:02d}_{block_color}_into_{tray_color}.jpg",
            )
        if measurement.failure is not None:
            detail = (
                "双帧皆空"
                if measurement.failure == "not_detected"
                else f"落点偏离期望槽位 {measurement.distance_m * 1000.0:.1f}mm"
            )
            return _Recheck(
                actual=None, image=image, fail_reason=f"复检消歧失败（{detail}）", fail_code="recheck_missed"
            )
        if measurement.image_path is None:
            # 证据缺失（issue #310 failure injection）：测量成功但后端没给证据帧——
            # 人工在场会话不静默放行，显式失败
            return _Recheck(
                actual=None,
                image=None,
                fail_reason="复检证据帧缺失（后端未返回图片路径）",
                fail_code="recheck_evidence_missing",
            )
        return _Recheck(actual=measurement.measured, image=image, fail_reason=None, fail_code=None)

    async def _settle_deviation(
        self,
        session: CompensationSession,
        *,
        block_color: str,
        tray_color: str,
        tray_key: str,
        block,
        tray,
        actual,
        commanded_pose: RobotPose,
        executed_pose: RobotPose,
        followed: bool,
    ) -> _Deviation:
        """子阶段 5：偏差结算（XY 对指令目标；yaw = 块-框相对角）+ 框角/几何守卫判定
        （学习前置）。产出经 _Deviation 视图对象返回（含落盘样本件）。"""
        dx = actual.x - tray.x
        dy = actual.y - tray.y
        yaw_err = frame_yaw_error_deg(recheck_angle_deg=actual.angle, tray_angle_deg=tray.angle)
        transport = transport_rotation_deg(recheck_angle_deg=actual.angle, pick_angle_deg=block.angle)
        # 框角一致性守卫（issue #272）：会话内托盘物理不动时框角跳变 = 检测伪影，
        # 该样本 yaw 拒学（XY 照学）；框角基准保持旧值，不被伪影污染。
        # ADR 0013：跳变也可能是板在放置/复检之间被转动——先尝试一次板跟随重同步
        # 基准（供后续样本），但本样本 yaw 口径已被污染，仍拒学
        previous_frame_angle = session.tray_frame_angles.get(tray_key)
        frame_jump_deg = (
            None if previous_frame_angle is None else abs(wrap_yaw_deviation_deg(tray.angle - previous_frame_angle))
        )
        frame_angle_suspect = frame_jump_deg is not None and frame_jump_deg > FRAME_ANGLE_GUARD_DEG
        if frame_angle_suspect:
            followed = await self._deps.try_session_board_follow(trigger="frame_angle_jump") or followed
        if previous_frame_angle is None or not frame_angle_suspect:
            session.tray_frame_angles[tray_key] = tray.angle
        # 几何疑似（issue #547 闸①）：框角跳变或本块发生过板跟随——残差含锚点
        # 传播/拟合误差（现场实锤 RMS 至 4.27mm），不是工具误差，yaw 与 XY 整体拒学；
        # 基准已经闸②重建，下一块即恢复学习
        geometry_suspect = frame_angle_suspect or followed
        # 首样本建基准豁免 10° 门（issue #662）：估计器空态（新经验/失效作废重建后）
        # 基准建立的合法性高于伪影防护——真实大残差（工具变化/误差台阶）若连首样本
        # 也硬拒，基准永远建不起来，系统死锁。后续样本继续受门，伪影防护语义不变。
        yaw_baseline_exempt = self._deps.experience.current.estimator.sample_count == 0
        yaw_learnable = (abs(yaw_err) <= YAW_LEARN_LIMIT_DEG or yaw_baseline_exempt) and not geometry_suspect
        if frame_angle_suspect:
            self._log(
                "compensation_frame_guard",
                f"轮{session.round_index} {block_color}→{tray_color}: 框角 {tray.angle:+.2f}° "
                f"相对该托盘基准 {previous_frame_angle:+.2f}° 跳变 {frame_jump_deg:.2f}°"
                f"（限 {FRAME_ANGLE_GUARD_DEG}°），判定检测伪影或板动，本块整体拒学",
            )
        self._log(
            "compensation_angles",
            f"轮{session.round_index} {block_color}→{tray_color}: "
            f"抓取角 {block.angle:+.2f}° 指令放置yaw {math.degrees(commanded_pose.rz):+.2f}° "
            f"实测放置yaw {math.degrees(executed_pose.rz):+.2f}° "
            f"复检块角 {actual.angle:+.2f}° 框角 {tray.angle:+.2f}°",
        )
        return _Deviation(
            dx=dx,
            dy=dy,
            yaw_err=yaw_err,
            transport=transport,
            frame_angle_suspect=frame_angle_suspect,
            followed=followed,
            geometry_suspect=geometry_suspect,
            yaw_learnable=yaw_learnable,
            yaw_baseline_exempt=yaw_baseline_exempt,
            # 指令/实测全量位姿只进落盘证据（gui 页面只消费 report_sample_row 形态）；
            # pose 序列化统一走 RobotPose.to_dict（float() 包装，issue #399）
            commanded=CommandedTarget(
                x_mm=tray.x * 1000.0,
                y_mm=tray.y * 1000.0,
                z_mm=tray.z * 1000.0,
                yaw_deg=math.degrees(commanded_pose.rz),
                pose=commanded_pose,
            ),
            executed=ExecutedPlacement(
                yaw_deg=math.degrees(executed_pose.rz),
                pose=executed_pose,
            ),
            actual=ActualMeasurement(
                x_mm=actual.x * 1000.0,
                y_mm=actual.y * 1000.0,
                z_mm=getattr(actual, "z", None),
                yaw_deg=actual.angle,
            ),
            deviation=PlacementDeviation(
                dx_mm=dx * 1000.0,
                dy_mm=dy * 1000.0,
                magnitude_mm=math.hypot(dx, dy) * 1000.0,
                yaw_err_deg=yaw_err,
                transport_rotation_deg=transport,
            ),
            yaw_chain=YawChain(
                pick_angle_deg=block.angle,
                commanded_place_yaw_deg=math.degrees(commanded_pose.rz),
                executed_place_yaw_deg=math.degrees(executed_pose.rz),
                recheck_angle_deg=actual.angle,
                tray_angle_deg=tray.angle,
            ),
        )

    async def _learn(
        self,
        session: CompensationSession,
        *,
        block_color: str,
        tray_color: str,
        dev: _Deviation,
        executed_pose: RobotPose,
    ) -> _Learning:
        """子阶段 6：学习（喂"应追加的修正增量"，实测残差的负值，积分进经验，issue #272），
        经管家提交（issue #308）：持久化成功才发布新快照。几何疑似样本（闸①）整体
        拒学——增量照常落盘作证据但不入账；yaw 超上限仅拒 yaw 通道；XY 增量另过
        估计器的自适应幅值门（闸③）。入账朝向用实测放置位姿（ADR 0013）。
        产出经 _Learning 视图对象返回。"""
        heading_frame = PlaceHeadingFrame.from_quaternion(executed_pose.quaternion)
        forward_m, left_m = heading_frame.world_to_heading((-dev.dx, -dev.dy))
        tool_push_correction = ToolPushCorrection(forward_m=forward_m, left_m=left_m)
        if dev.geometry_suspect:
            accepted = False
            self._log(
                "compensation_geometry_suspect",
                f"轮{session.round_index} {block_color}→{tray_color}: "
                f"{'框角疑似' if dev.frame_angle_suspect else '本块发生过板跟随'}，"
                f"残差含几何污染（{math.hypot(dev.dx, dev.dy) * 1000.0:.2f}mm 仅落盘），yaw/XY 整体拒学",
            )
        else:
            accepted, _ = await self._deps.experience.record_observation(
                yaw_sample_deg=-dev.yaw_err if dev.yaw_learnable else None,
                fingerprints=session.session_fingerprints,
                tool_push_increment=tool_push_correction,
            )
            if dev.yaw_learnable and dev.yaw_baseline_exempt and abs(dev.yaw_err) > YAW_LEARN_LIMIT_DEG:
                self._log(
                    "compensation_yaw_baseline_exempt",
                    f"轮{session.round_index} {block_color}→{tray_color}: 首样本建基准豁免 "
                    f"{YAW_LEARN_LIMIT_DEG:.0f}° 门（issue #662），块-框 yaw {dev.yaw_err:+.2f}° 全量入账",
                )
        if not dev.yaw_learnable and not dev.geometry_suspect:
            self._log(
                "compensation_yaw_skipped",
                f"{block_color}→{tray_color} 块-框 yaw {dev.yaw_err:+.2f}° 超学习上限，仅学 XY",
            )
        if not accepted and not dev.geometry_suspect:
            self._log("compensation_reject", f"{block_color}→{tray_color} 偏差超闸门阈值，不入经验")
        return _Learning(
            accepted=accepted,
            tool_push_increment=ToolPushIncrement(
                heading_deg=math.degrees(heading_frame.heading_rad),
                forward_mm=forward_m * 1000.0,
                left_mm=left_m * 1000.0,
            ),
            yaw_status=(
                "skipped_frame_guard"
                if dev.frame_angle_suspect
                else "skipped_board_follow"
                if dev.followed
                else "learned"
                if dev.yaw_learnable
                else "skipped_outlier"
            ),
        )

    def _log(self, action: str, message: str) -> None:
        """协作者内部日志转发（deps 注入回调）。"""
        self._deps.log(action, message)


class PlacementCompensationService:
    """放置自动补偿深模块；REST adapter 只做请求校验和错误转换。"""

    def __init__(
        self,
        *,
        robot,
        camera_model_store: CameraModelStore,
        store: PlacementCompensationStore,
        config: AppConfig,
        motion,
        is_task_busy: Callable[[], bool],
        vision,
        motion_hub: MotionControlHub | None = None,
        verticality_store=None,
        tool_calibration_store=None,
        logger=None,
        measurement: CenteredMeasurement | None = None,
        tray_search_stations: Callable[[], list[str]] | None = None,
    ) -> None:
        self._robot = robot
        self._camera_model_store = camera_model_store
        self._store = store
        self._config = config
        self._motion_manager = motion
        self._motion = None
        self._is_task_busy = is_task_busy
        self._motion_hub = motion_hub
        self._verticality_store = verticality_store
        self._tool_calibration_store = tool_calibration_store
        self._logger = logger
        # 归中双拍测量入口（issue #673，期 5）：None = 未接线旧行为边界（三处
        # 测量现状单拍）；接线后由其内部按开关与归中前提决定双拍/单拍
        self._measurement = measurement
        # 目标区站位清单提供者（2026-09-27 学习跳两块事故）：主位失检时逐站位
        # 换位重试——子站位与主位同等重要；None = 未接线（行为与旧版一致）
        self._tray_search_stations = tray_search_stations
        # 视觉只跨 VisionService 高阶 seam（issue #310）：落槽测量、消歧与排除语义
        # 全归它拥有；本服务不再认识 concrete backend，也不自建 VisionService
        self._vision = vision
        # 跨会话页内留存（issue #423 边界裁定）：完成态报告与验证 verdict 历史供 A/B
        # 对比，跨越 dismiss 边界存活（dismiss 后仍展示，仅 start 清报告），不属于
        # 单会话状态，故留在服务侧而不进 CompensationSession
        self._last_report: dict[str, Any] | None = None
        self._verdict_history: list[dict[str, Any]] = []
        # 双指纹轨（issue #423 显式化）：_fingerprints 是 refresh_state 维护的"当前
        # 标定指纹"（correction_snapshot 失效链判定与页面 fingerprints_match 用）；
        # 会话采集指纹（start 锁定、学习入账绑定）在 CompensationSession.session_fingerprints
        self._fingerprints: dict[str, str] = {}
        marker = self._store.load_session_marker()
        self._session = CompensationSession(
            stage=CompensationStage.RECOVERY_REQUIRED if marker else CompensationStage.IDLE,
            held=bool(marker and marker.get("held")),
            error="backend_restarted" if marker else None,
        )
        self._lock = asyncio.Lock()
        self._runner: SequenceRunner | None = None
        self._cancel_requested = asyncio.Event()
        self._round_finished = asyncio.Event()
        self._round_finished.set()
        if marker and self._motion_hub is not None:
            self._motion_hub.activate("compensation")
        if self._motion_hub is not None:
            # 僵持自动释放判据（issue #667 期 4c）：is_active 含 RUNNING/
            # WAITING_RESET/RECOVERY_REQUIRED（恢复与轮间等待也是活跃占用）
            self._motion_hub.register_liveness("compensation", self.is_active)
        # 经验状态管家（issue #308）：已发布快照 + 提交锁的唯一拥有者；
        # 本类不再直接持有/涂改经验状态，变更只能走管家具名窗口
        self._experience = CompensationExperience(store)
        # 单块放置流程协作者（issue #783）：六子阶段单点实现；依赖束注入服务 I/O 入口
        # 与回调（marker 持久化/板跟随裁决/经验管家/correction 快照/运动快照），
        # 协作者零服务私有状态
        self._place_flow = PlaceBlockFlow(
            deps=PlaceBlockDeps(
                robot=self._robot,
                vision=self._vision,
                store=self._store,
                config=self._config,
                measurement=self._measurement,
                experience=self._experience,
                get_motion=lambda: self._motion,
                tray_search_stations=self._tray_search_stations,
                correction_snapshot=self.correction_snapshot,
                try_session_board_follow=self._try_session_board_follow,
                persist_marker=self._persist_marker,
                log=self._log,
            )
        )
        self.refresh_state()

    # ─── 经验读写（provider 热路径只读内存快照） ───

    def layer_fingerprints(self) -> dict[str, str]:
        try:
            return resolve_calibration_fingerprints(
                self._camera_model_store,
                verticality_fingerprint=(
                    self._verticality_store.fingerprint() if self._verticality_store is not None else None
                ),
                # 杯尖偏心（issue #735 失效链第三键）：重测/置零/删除 → 指纹变 → 经验作废
                cup_eccentricity_fingerprint=(
                    self._tool_calibration_store.fingerprint() if self._tool_calibration_store is not None else None
                ),
                # 运行时畸变开关（issue #670 期 1）：False 时指纹取等效指纹——开关翻转 +
                # 重启 → 指纹变 → 补偿经验按失效语义自动作废（诚实清零）
                distortion_apply=bool(getattr(self._config, "camera_distortion_apply", True)),
            )
        except (LookupError, ValueError) as exc:
            raise CompensationSessionError(
                "三类默认 N 点标定未全部就绪，且 Homography 不允许回退",
                status_code=409,
                reason="homography_not_ready",
            ) from exc

    def refresh_state(self) -> ExperienceState:
        """标定失效链重载（启动/垂直度标定变更后）：重解析指纹 + 管家从盘重读。"""
        try:
            fingerprints = self.layer_fingerprints()
        except CompensationSessionError:
            fingerprints = {}
        self._fingerprints = fingerprints
        return self._experience.reload()

    def correction_snapshot(self, tray_key: str | None) -> PlacementCompensationSnapshot:
        """robot 热路径读取器：共享学习 yaw、板安全 yaw 与工具朝向系 XY 的同一不可变快照。

        v6（issue #331，ADR 0013）：yaw 并单层共享——残差定义已减当次现测槽框角，
        槽固有角偏进不了残差，逐槽层已取消。通道级启停（issue #272）：xy_active /
        yaw_active 两个独立安全阀——某通道异常时可单独关闭，不放弃另一通道。
        板 yaw 偏移（issue #273，ADR 0011）：板位姿跟随累计的真实旋转按 wrap90 折叠
        施加到放置 yaw——板位姿事实而非学习经验，随 yaw 通道安全阀一并关闭。
        """
        state = self._experience.current
        if not tray_key or not state.is_bound_to(self._fingerprints):
            return PlacementCompensationSnapshot()
        learned_yaw = state.estimator.yaw_deg if state.yaw_active else 0.0
        board_yaw = wrap_yaw_deviation_deg(state.board_yaw_offset_deg) if state.yaw_active else 0.0
        tool_push = state.tool_push_estimator.correction if state.xy_active else ToolPushCorrection()
        return PlacementCompensationSnapshot(
            learned_yaw_deg=learned_yaw,
            board_yaw_deg=board_yaw,
            tool_push_correction=tool_push,
        )

    # ─── 板位姿跟随（issue #273，ADR 0011） ───

    @property
    def board_anchor(self) -> dict[str, SlotObservation] | None:
        """当前板位姿锚点（六槽 constellation）；无锚点返回 None。"""
        anchor = self._experience.current.board_anchor
        return None if anchor is None else dict(anchor)

    async def set_board_anchor(self, anchor: dict[str, SlotObservation], *, reason: str) -> ExperienceState:
        """锚点建档：学习会话记录 / v3 旧经验首局自举。不动估计值，记审计日志。

        指纹失效=作废（issue #659）：能解析到当前标定指纹时随建档清零重绑；
        解析不到（缺标定层）保持旧语义只建档。
        """
        try:
            fingerprints = self.layer_fingerprints()
        except CompensationSessionError:
            fingerprints = None
        new_state = await self._experience.record_anchor(anchor, fingerprints=fingerprints)
        self._log("compensation_board_anchor", f"板位姿锚点已建档（{reason}，{len(anchor)} 槽）")
        return new_state

    async def apply_board_follow(
        self, transform: BoardTransform, observed_anchor: dict[str, SlotObservation]
    ) -> ExperienceState:
        """板位姿跟随：累计板真实转角并更新锚点，不旋转工具推压经验。"""
        before = self._experience.current
        new_state = await self._experience.apply_board_follow(transform, observed_anchor)
        self._log(
            "compensation_board_follow",
            f"板位姿跟随：平移 ({transform.dx_m * 1000.0:+.1f}, {transform.dy_m * 1000.0:+.1f})mm "
            f"旋转 {transform.rotation_deg:+.2f}°（inlier {transform.inlier_count}，"
            f"RMS {transform.rms_residual_m * 1000.0:.2f}mm）；"
            f"板 yaw 偏移 {before.board_yaw_offset_deg:+.2f}° → {new_state.board_yaw_offset_deg:+.2f}°"
            f"（施加 {wrap_yaw_deviation_deg(new_state.board_yaw_offset_deg):+.2f}°）",
        )
        return new_state

    # ─── 会话内自动板跟随（ADR 0013）：几何可信即跟随后续学，矛盾才停 ───

    async def _try_session_board_follow(self, *, trigger: str) -> bool:
        """守卫触发后的板跟随裁决：全板观测估计 M → 持久化 → 内存基线随 M 更新。

        返回 False = 锚点不足或几何不可重建（调用方判样本失败，不猜）。
        提交顺序（issue #311 同口径）：补偿持久化成功后才更新会话内存基线。
        """
        if len(self._session.anchor_slots) < 3:
            self._log(
                "compensation_board_follow",
                f"触发 {trigger}，但会话锚点仅 {len(self._session.anchor_slots)} 槽（<3），无法几何裁决",
            )
            return False
        observed = await self._observe_board_in_session()
        transform = estimate_board_transform(observed=observed, anchor=self._session.anchor_slots)
        if transform is None:
            self._log(
                "compensation_board_follow",
                f"触发 {trigger}，板位姿不可重建（检出 {len(observed)} 点）——特征不足或几何矛盾，该块停止",
            )
            return False
        if transform.rms_residual_m > BOARD_FOLLOW_MAX_RMS_RESIDUAL_M:
            self._log(
                "compensation_board_follow",
                f"触发 {trigger}，板位姿拟合质量不足（inlier {transform.inlier_count}，"
                f"RMS {transform.rms_residual_m * 1000.0:.2f}mm，"
                f"限 {BOARD_FOLLOW_MAX_RMS_RESIDUAL_M * 1000.0:.1f}mm）——该块停止",
            )
            return False
        # 先把会话锚点同步进经验（传播基准），再跟随——锚点更新语义（观测优先、遮挡
        # 由 M 传播）归 ExperienceState.with_board_follow 单点拥有；未绑定态随建档
        # 按会话指纹作废重绑（issue #659），跟随在干净账上从 0 累计
        await self._experience.record_anchor(
            self._session.anchor_slots, fingerprints=self._session.session_fingerprints
        )
        new_state = await self._experience.apply_board_follow(transform, observed)
        # 会话内存基线随 M 更新：四件套同变换约束由状态对象方法内聚（issue #423），
        # 施加数学归 BoardTransform 施加器单点（issue #388）；守卫基准观测优先
        # （issue #547 闸②）——跟随成功即几何自证，新鲜观测接管基准
        self._session.apply_board_transform(transform, new_state.board_anchor, observed=observed)
        self._log(
            "compensation_board_follow",
            f"会话内板跟随（触发 {trigger}）：平移 ({transform.dx_m * 1000.0:+.1f}, "
            f"{transform.dy_m * 1000.0:+.1f})mm 旋转 {transform.rotation_deg:+.2f}°，"
            f"inlier {transform.inlier_count}，RMS {transform.rms_residual_m * 1000.0:.2f}mm——续学",
        )
        return True

    async def _observe_board_in_session(self) -> dict[str, SlotObservation]:
        """会话内全板观测（ADR 0013，薄包装）：委托模块级 observe_board_in_session。"""
        return await observe_board_in_session(session=self._session, robot=self._robot, vision=self._vision)

    async def _bootstrap_board_baseline(self, session: CompensationSession) -> None:
        """开局全板观测建档（ADR 0013，BoardBaselineStep 回调）：会话开始即一次全板
        观测，六槽锚点/守卫基准全部就位——板跟随从第一轮第一块起可用，消除逐槽
        累积的前两块窗口。

        观测走模块级 `observe_board_in_session` 且显式传参 ``session``（与回调入参
        同对象），不绕经服务侧 `self._session`——基线回调可携带会话参数独立调用。
        """
        await self._motion.move_to_target_observation()
        session.bootstrap_board_baseline(
            await observe_board_in_session(session=session, robot=self._robot, vision=self._vision)
        )
        self._log(
            "compensation_board_anchor",
            f"开局全板观测建档（{len(session.anchor_slots)} 槽）",
        )

    async def set_layers(
        self,
        *,
        xy_active: bool | None = None,
        yaw_active: bool | None = None,
    ) -> ExperienceState:
        """启停补偿通道（不影响样本数据；指纹沿用经验采集时绑定值）。写审计日志。

        经管家提交（issue #308）：与学习入账同一把锁序列化，写盘移出事件循环。
        """
        before = self._experience.current.activation_flags()
        new_state = await self._experience.set_activation(
            xy_active=xy_active,
            yaw_active=yaw_active,
        )
        after = new_state.activation_flags()
        if after != before:
            self._log("compensation_set_layers", f"补偿通道启停变更: {before} → {after}")
        return new_state

    async def reset_experience(self) -> ExperienceState:
        """清空经验（保留会话数据与通道启停）；指纹绑定当前标定。写审计日志。

        ExperienceState 在重置估计器时保留整套启停标记（issue #281），避免把操作工
        关掉的 yaw 安全阀静默打开；"清空经验"无权代替操作工修改通道决策。
        """
        prior = self._experience.current.estimator
        try:
            fingerprints = self.layer_fingerprints()
        except CompensationSessionError:
            fingerprints = {}
        new_state = await self._experience.reset(fingerprints)
        self._log(
            "compensation_reset_experience",
            f"补偿经验已清空（清前共享 yaw {prior.yaw_deg:+.2f}°，样本数 {prior.sample_count}）",
        )
        return new_state

    # ─── 会话生命周期 ───

    def is_active(self) -> bool:
        return self._session.stage in (
            CompensationStage.RUNNING,
            CompensationStage.WAITING_RESET,
            CompensationStage.RECOVERY_REQUIRED,
        )

    @property
    def session(self) -> CompensationSession:
        """当前会话状态值对象（公开只读，issue #781）。

        消费方（展示/测试）只读会话字段经此属性；会话写仍走服务方法或 start/
        resolve_recovery/dismiss 整体替换。
        """
        return self._session

    async def precheck(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = [
            {
                "kind": "vision_backend",
                "ok": self._config.vision_backend == "opencv",
                "reason": None if self._config.vision_backend == "opencv" else "opencv_backend_required",
            }
        ]
        try:
            fingerprints = await asyncio.to_thread(self.layer_fingerprints)
            items.extend(
                {"kind": "homography", "scope": key, "ok": True, "fingerprint": value}
                for key, value in fingerprints.items()
            )
        except CompensationSessionError as exc:
            items.append({"kind": "homography", "ok": False, "reason": exc.reason})
        items.extend(self._robot.waypoint_readiness([SOURCE_WAYPOINT, TARGET_WAYPOINT]))
        robot_ok, vision_ok = await asyncio.gather(self._robot.probe(), self._vision.probe())
        items.extend(
            (
                {"kind": "robot", "ok": robot_ok, "reason": None if robot_ok else "robot_unavailable"},
                {"kind": "vision", "ok": vision_ok, "reason": None if vision_ok else "vision_unavailable"},
                {
                    "kind": "task_mutex",
                    "ok": not self._is_task_busy(),
                    "reason": "task_busy" if self._is_task_busy() else None,
                },
            )
        )
        return items

    @logged("placement_compensation")
    async def start(
        self,
        *,
        mode: str,
        rounds: int = DEFAULT_ROUNDS,
        block_colors: list[str] | None = None,
        tray_colors: list[str] | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if self._session.stage is not CompensationStage.IDLE:
                raise CompensationSessionError("请先继续或结束当前补偿会话", status_code=409, reason="session_not_idle")
            if mode not in ("learn", "verify"):
                raise CompensationSessionError("模式必须为 learn 或 verify")
            if rounds < 1:
                raise CompensationSessionError("轮数必须 >= 1")
            blocks = tuple(to_en(color) for color in (block_colors or DEFAULT_COLORS))
            trays = tuple(to_en(color) for color in (tray_colors or DEFAULT_COLORS))
            if len(blocks) != len(trays):
                raise CompensationSessionError("块色与托盘色数量必须相等（双射映射）")
            try:
                if self._motion_hub is not None:
                    self._motion_hub.activate("compensation")
            except MotionBusyError as exc:
                raise CompensationSessionError(str(exc), status_code=409, reason="task_busy") from exc
            self._session = CompensationSession(
                stage=CompensationStage.RUNNING,
                mode=mode,
                rounds_total=rounds,
                block_colors=blocks,
                tray_colors=trays,
                seed=seed,
            )
            self._last_report = None  # 跨会话页内留存：新会话开始才清上一份报告
            self._cancel_requested.clear()
            # 序列即数据（issue #781）：BoardBaselineStep 开局建档 + 每轮一个
            # RoundStep（id round_1..round_N，引擎唯一 id 约束）；自动步由本方法
            # 锁外驱动整轮（placement AutomaticStep 先例）
            self._runner = SequenceRunner(self._build_sequence(rounds))
            # start 后半段（机器人任务建立 → 预检/指纹 → 会话目录与 marker 落盘）整体
            # 受回滚段保护（issue #1033）：任一步 I/O 失败回 IDLE 并释放 hub，不残留
            # 半启动会话（stage=RUNNING 且无驱动 = 无出口）
            try:
                self._motion = await self._motion_manager.start_task2()
                precheck = await self.precheck()
                failed = [item for item in precheck if not item.get("ok")]
                if failed:
                    raise CompensationSessionError(
                        "补偿会话预检未通过", status_code=409, reason=str(failed[0].get("reason") or "precheck_failed")
                    )
                fingerprints = await asyncio.to_thread(self.layer_fingerprints)
                session_dir = await asyncio.to_thread(self._store.new_session_dir)
                self._session.session_dir = str(session_dir)
                self._session.round_index = 1
                self._session.session_fingerprints = fingerprints
                await self._persist_marker()
            except BaseException:
                self._session = CompensationSession()
                self._runner = None
                self._motion = None
                if self._motion_hub is not None:
                    self._motion_hub.deactivate("compensation")
                raise
        # 锁外驱动序列至首轮完成：BoardBaselineStep（若存在，删步抽检下即不存在）→
        # 首轮（轮编排单点）；异常经 _abort 收尾（开局建档失败同样清理，不再残留半启动会话）
        self._round_finished.clear()
        try:
            while not self._runner.completed and not isinstance(self._runner.current, RoundStep):
                await self._drive_step(self._runner.current_id)
        except Exception as exc:
            await self._abort(exc)
            if isinstance(exc, CompensationSessionError):
                raise
            raise CompensationSessionError(str(exc), status_code=500, reason="round_failed") from exc
        finally:
            self._round_finished.set()
        await self._drive_current_round()  # round_1：驱动 + 轮末统计 + 前进/等待
        return self.session_view()

    @logged("placement_compensation")
    async def confirm_reset(self) -> dict[str, Any]:
        """人工已把块摆回源区：进入下一轮或收尾。"""
        async with self._lock:
            if self._session.stage is not CompensationStage.WAITING_RESET:
                raise CompensationSessionError("当前会话不在等待摆回状态", status_code=409, reason="not_waiting_reset")
            self._session.clear_placements()  # 轮间人工摆回（issue #291）：场上无残留，排除集随轮清空
            self._session.stage = CompensationStage.RUNNING
            self._session.round_index += 1
            try:
                await self._persist_marker()
            except BaseException:
                # marker 写盘失败回滚到等待摆回态（issue #1033）：样本与会话数据完好，
                # 可重试确认或取消，不残留无驱动的 RUNNING
                self._session.stage = CompensationStage.WAITING_RESET
                self._session.round_index -= 1
                raise
        # 锁外驱动下一轮 RoundStep（轮编排单点：驱动 + 轮末统计 + 前进/等待；
        # 游标停在 round_N，引擎守卫校验 id）
        await self._drive_current_round()
        return self.session_view()

    # ─── 序列驱动（issue #781：引擎一致性预留；不暴露 REST——正常流程由
    # start/confirm_reset 锁外驱动，本组方法仅保证与引擎统一的步骤驱动面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """当前步骤就位（board_baseline/round 步均无机器就位动作，基类缺省无操作）。"""
        async with self._lock:
            if self._runner is None:
                raise CompensationSessionError("当前会话不在序列中", status_code=409, reason="not_in_sequence")
            try:
                await self._runner.prepare_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise CompensationSessionError(str(exc), status_code=409, reason="wrong_stage") from exc
            return self.session_view()

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """确认推进当前步骤（引擎一致性预留：正常流程由 start/confirm_reset 锁外驱动）。"""
        async with self._lock:
            if self._runner is None:
                raise CompensationSessionError("当前会话不在序列中", status_code=409, reason="not_in_sequence")
            try:
                await self._runner.confirm_step(self._session, step_id, payload)
            except SequenceError as exc:
                raise CompensationSessionError(str(exc), status_code=409, reason="wrong_stage") from exc
            return self.session_view()

    async def skip_step(self, step_id: str) -> dict[str, Any]:
        """跳过当前可选步骤（仅 BoardBaselineStep 可选；RoundStep 基类拒绝）。"""
        async with self._lock:
            if self._runner is None:
                raise CompensationSessionError("当前会话不在序列中", status_code=409, reason="not_in_sequence")
            try:
                await self._runner.skip_step(self._session, step_id)
            except SequenceError as exc:
                raise CompensationSessionError(str(exc), status_code=409, reason="wrong_stage") from exc
            return self.session_view()

    @logged("placement_compensation")
    async def cancel(self) -> dict[str, Any]:
        """安全取消：执行中轮次先等其到达检查点完成收尾（避免与运动序列交错）。"""
        async with self._lock:
            session = self._session
            if session.stage not in (CompensationStage.RUNNING, CompensationStage.WAITING_RESET):
                raise CompensationSessionError("当前会话不可取消", status_code=409, reason="not_cancellable")
            was_running = session.stage is CompensationStage.RUNNING
            self._cancel_requested.set()
        if was_running:
            # start/confirm_reset 侧的检查点会抛取消错误并执行 _abort 收尾，这里只等不重复清理；
            # 等待后仍 RUNNING = 驱动链已终止但收尾未执行（收尾失败泄漏，issue #1033），
            # 走同一收尾路径强制退出
            await self._round_finished.wait()
            if self._session.stage is CompensationStage.RUNNING:
                await self._cancel_cleanup()
            return self.session_view()
        await self._cancel_cleanup()
        return self.session_view()

    async def _cancel_cleanup(self) -> None:
        """取消收尾单点（issue #1033 提取）：释放持物 → 回观察位 → teardown。"""
        try:
            if self._session.held:
                await self._robot.release()
            if self._motion is not None:
                await self._motion.return_home()
        finally:
            await self._teardown(error="已人工取消")

    async def resolve_recovery(self) -> dict[str, Any]:
        """后端重启后的恢复确认：人工已确认现场安全，释放占用。"""
        async with self._lock:
            if self._session.stage is not CompensationStage.RECOVERY_REQUIRED:
                raise CompensationSessionError("当前会话不在恢复态", status_code=409, reason="not_recovery")
            if self._motion_hub is not None:
                self._motion_hub.deactivate("compensation")
            self._store.clear_session_marker()
            self._runner = None
            self._session = CompensationSession()
        return self.session_view()

    @logged("placement_compensation")
    async def dismiss(self) -> dict[str, Any]:
        """完成态确认退出（issue #272）：报告已落盘并留存于 last_report，回 idle 可开新会话。

        经验不清空——新会话在既有经验上续学（与六自由度「继续校正」语义一致）；
        清空经验只能走 reset_experience 显式操作。
        """
        async with self._lock:
            if self._session.stage is not CompensationStage.COMPLETE:
                raise CompensationSessionError("当前会话不在完成态", status_code=409, reason="not_complete")
            self._runner = None
            self._session = CompensationSession()
        return self.session_view()

    async def _abort(self, exc: Exception) -> None:
        session = self._session
        session.error = str(exc)
        try:
            if session.held:
                await self._robot.release()
            if self._motion is not None:
                await self._motion.return_home()
        except Exception:  # noqa: BLE001 - 收尾失败不掩盖原错误
            pass
        await self._teardown(error=str(exc))

    async def _teardown(self, *, error: str | None) -> None:
        # 状态机出口（纯内存 + hub 释放）先行（issue #1033）：marker 清除与样本落盘的
        # I/O 失败（盘满/权限）不得把会话留在 RUNNING 无出口；marker 先于样本清除——
        # unlink 不受盘满影响，样本落盘最易失败放最后，失败在完成清理后自然上抛
        # （样本此前每轮末已落盘，对齐 _abort「收尾失败不掩盖原错误」先例，不加兜底）
        self._session.stage = CompensationStage.IDLE
        self._session.held = False
        self._session.error = error
        self._runner = None
        self._motion = None
        if self._motion_hub is not None:
            self._motion_hub.deactivate("compensation")
        self._store.clear_session_marker()
        await asyncio.to_thread(self._persist_samples)

    def _build_sequence(self, rounds: int) -> tuple[CalibrationStep, ...]:
        """按 COMPENSATION_SEQUENCE 实例化本会话步骤：BoardBaselineStep 单例开局
        建档；RoundStep 逐轮实例化（id round_1..round_N，引擎唯一 id 约束）。
        rounds 只在 start 时确定，故轮次步骤在此展开（序列即数据，删一步只改元组）。"""
        deps = CompensationStepDeps(
            bootstrap_board_baseline=self._bootstrap_board_baseline,
            run_round=self._run_round,
        )
        steps: list[CalibrationStep] = []
        for step_cls in COMPENSATION_SEQUENCE:
            if step_cls is BoardBaselineStep:
                steps.append(step_cls(deps))
            elif step_cls is RoundStep:
                steps.extend(step_cls(deps, round_index=round_index) for round_index in range(1, rounds + 1))
            else:
                # 序列即数据：加一步 = 步骤类 + 元组一行；未知类以同一 deps 构造器兜底，
                # 单参构造（BoardBaselineStep 同构）即可被逐类实例化
                steps.append(step_cls(deps))
        return tuple(steps)

    async def _drive_step(self, step_id: str | None) -> None:
        """锁外驱动当前序列步骤（start/confirm_reset 共用）；取消经 _cancel_requested
        在 _run_round 原子检查点协作退出。"""
        if step_id is None:
            return
        await self._runner.confirm_step(self._session, step_id)

    async def _drive_current_round(self) -> None:
        """单轮编排单点（issue #783）：start/confirm_reset 共用的轮循环入口——
        锁外驱动当前 RoundStep（引擎守卫校验 id）→ 轮末统计 → 前进裁决
        （末轮 _finalize / 否则 WAITING_RESET）；异常经 _abort 收尾。"""
        self._round_finished.clear()
        try:
            await self._drive_step(self._runner.current_id)
            # 轮末收尾（统计/_finalize/WAITING_RESET marker）与轮内失败同走 _abort 收尾
            # （issue #1033）：收尾链 I/O 失败不再绕过收尾把会话留在 RUNNING
            await self._advance_or_wait()
        except Exception as exc:
            await self._abort(exc)
            if isinstance(exc, CompensationSessionError):
                raise
            raise CompensationSessionError(str(exc), status_code=500, reason="round_failed") from exc
        finally:
            self._round_finished.set()

    async def _advance_or_wait(self) -> None:
        """轮末前进裁决（issue #783）：末轮 _finalize，否则置 WAITING_RESET 并持久化 marker。"""
        session = self._session
        self._record_round_stats()
        if session.round_index >= session.rounds_total:
            await self._finalize()
        else:
            session.stage = CompensationStage.WAITING_RESET
            await self._persist_marker()

    def _record_round_stats(self) -> None:
        """轮末统计（issue #277）：整轮 0 有效样本写 warning 并暴露到 session_view——
        目标区托盘未就位/源区无块时空转一轮不再静默（2026-08-07 实锤：轮 1 六块
        全部"目标区未检出托盘"空转 6.9s 即过，用户观感等同"轮次被跳过"）。
        统计计算提为模块级纯函数 ``_round_stats``（issue #783）。"""
        session = self._session
        stats = _round_stats(session)
        session.last_round = stats
        if stats["total"] and stats["accepted"] == 0:
            self._log(
                "compensation_zero_sample_round",
                f"轮 {session.round_index} 无有效样本（{stats['total']} 块全部失败）"
                "——目标区托盘未就位/源区无块？请检查现场后再继续",
                level="warning",
            )

    async def _finalize(self) -> None:
        session = self._session
        meta = _report_meta(session)
        session.last_verdict = meta["verify_verdict"]
        report = render_session_report(session.samples, meta=meta)
        session_dir = Path(session.session_dir) if session.session_dir else None
        if session_dir is not None:
            # 验收档案经 atomic_io 原子写（临时文件+fsync+原子替换，issue #1038）：
            # 直写（truncate→写→close 无 fsync）断电窗口会留半截/空 report.txt；
            # 同文件其余 I/O 全部 to_thread，此处阻塞写盘同样卸载到线程池
            await asyncio.to_thread(write_text_atomic, session_dir / "report.txt", report)
        # 结构化报告留存（页内展示，issue #272）：与 report.txt 同源，dismiss 后不消失
        self._last_report = {
            "mode": session.mode,
            "rounds": session.rounds_total,
            "session_dir": session.session_dir,
            "finished_at": datetime.now().isoformat(),
            "samples": [report_sample_row(sample) for sample in session.samples],
            "axis_spread": meta["axis_spread"],
            "warnings": meta["warnings"],
            "learn_note": meta["learn_note"],
            "verify_verdict": meta["verify_verdict"],
            "regression": meta["regression"],
        }
        if session.mode == "verify" and meta["verify_verdict"] is not None:
            state = self._experience.current
            self._verdict_history.append(
                {
                    "finished_at": self._last_report["finished_at"],
                    "session_dir": session.session_dir,
                    "verdict": meta["verify_verdict"],
                    "layers": state.activation_flags(),
                }
            )
            self._verdict_history = self._verdict_history[-VERDICT_HISTORY_LIMIT:]
        self._store.clear_session_marker()
        if self._motion_hub is not None:
            self._motion_hub.deactivate("compensation")
        session.stage = CompensationStage.COMPLETE
        session.held = False
        self._motion = None
        # 板位姿锚点建档（issue #273）：会话测得的六槽 constellation 随经验落盘，
        # 作为任务二开局对齐与局中跟随的比对基准；经管家提交（issue #308）
        if session.anchor_slots:
            await self._experience.record_anchor(session.anchor_slots, fingerprints=session.session_fingerprints)
            self._log("compensation_board_anchor", f"板位姿锚点已建档（学习会话，{len(session.anchor_slots)} 槽）")
        self._log("compensation_complete", f"补偿会话完成（{session.mode}，{len(session.samples)} 样本）")

    # ─── 单轮编排 ───

    async def _run_round(self, session: CompensationSession) -> None:
        """单轮自动执行：随机错排映射 + 逐块单块流程（协作者单点实现，issue #783）。"""
        mapping = dict(zip(session.block_colors, _derangement(session.block_colors, session.tray_colors, session.rng)))
        session.mapping = mapping
        session.round_mappings.append(dict(mapping))
        self._log(
            "compensation_round", f"轮 {session.round_index}/{session.rounds_total} 映射: {format_mapping(mapping)}"
        )
        for block_color in session.block_colors:
            self._raise_if_cancelled()
            await self._place_flow.place_one(session, block_color=block_color, tray_color=mapping[block_color])
            self._raise_if_cancelled()
        await asyncio.to_thread(self._persist_samples)

    def _raise_if_cancelled(self) -> None:
        if self._cancel_requested.is_set():
            raise CompensationSessionError("会话已取消", reason="cancelled")

    # ─── 状态出口 ───

    def session_view(self) -> dict[str, Any]:
        view = build_session_view(
            self._session,
            state=self._experience.current,
            fingerprints=self._fingerprints,
            report=self._last_report,
            verdict_history=self._verdict_history,
        )
        return self._aggregate(view)

    def _aggregate(self, view: dict[str, Any]) -> dict[str, Any]:
        """就地补齐序列聚合（sequence/current/view）——runner 与会话同生命周期；
        前端忽略未知键（stage 仍为生命周期五值，不用游标派生）。"""
        if self._runner is None:
            view["sequence"] = []
            view["current"] = None
            view["view"] = {}
            return view
        aggregate = self._runner.view(self._session)
        view["sequence"] = aggregate["sequence"]
        view["current"] = aggregate["current"]
        view["view"] = aggregate["view"]
        return view

    # ─── 落盘与内部工具 ───

    def _persist_samples(self) -> None:
        """样本落盘（I/O 薄包装）：载荷拼装委托模块级纯函数 ``_build_samples_payload``。"""
        session = self._session
        if not session.session_dir:
            return
        self._store.save_session_payload(Path(session.session_dir), _build_samples_payload(session))

    async def _persist_marker(self) -> None:
        await asyncio.to_thread(self._persist_marker_sync)

    def _persist_marker_sync(self) -> None:
        """会话恢复标记写盘（I/O 薄包装）：载荷单点派生自 ``_session_marker_payload``。"""
        self._store.save_session_marker(_session_marker_payload(self._session))

    def _log(self, action: str, message: str, level: str = "info") -> None:
        if self._logger is not None:
            self._logger.log("placement_compensation", action, message, level)


# ─── 会话编排/落盘的模块级纯函数（issue #783 收敛，对齐 build_session_view 范式） ───


def _round_stats(session: CompensationSession) -> dict[str, Any]:
    """轮末统计（issue #277 的统计计算，issue #783 提为模块级纯函数）：整轮样本总数
    与有效接受数（验证模式全部计入）。"""
    samples = [sample for sample in session.samples if sample.round == session.round_index]
    accepted = sum(1 for sample in samples if sample.status == "ok" and (session.mode == "verify" or sample.accepted))
    return {"round": session.round_index, "total": len(samples), "accepted": accepted}


def _derangement(block_colors: tuple[str, ...], tray_colors: tuple[str, ...], rng: random.Random) -> list[str]:
    """随机错排：块→托盘必异色（同色配对时复检同帧消歧不可靠，#260 教训）。

    block/tray 色为会话在用的英文色（start 已校验等长）；rng 为会话期 RNG
    （issue #783 收敛入 CompensationSession 值对象）。"""
    if len(tray_colors) < 2:
        raise CompensationSessionError("至少需要两种颜色才能生成无同色配对的映射")
    shuffled = list(tray_colors)
    for _ in range(100):
        rng.shuffle(shuffled)
        if all(block != tray for block, tray in zip(block_colors, shuffled)):
            return list(shuffled)
    raise CompensationSessionError("随机错排映射生成失败", reason="mapping_failed")


def _session_marker_payload(session: CompensationSession) -> dict[str, Any]:
    """会话恢复标记载荷单点派生（issue #783）：marker 各键由会话状态派生，杜绝
    marker 与 session.stage 双轨手写同步的漂移风险。"""
    return {
        "stage": session.stage.value,
        "mode": session.mode,
        "round_index": session.round_index,
        "held": session.held,
        "session_dir": session.session_dir,
    }


def _build_samples_payload(session: CompensationSession) -> dict[str, Any]:
    """会话样本落盘载荷（issue #783 提为模块级纯函数，原 ``_persist_samples`` 的拼装）。"""
    return {
        "version": 1,
        "mode": session.mode,
        "rounds": session.rounds_total,
        "block_colors": list(session.block_colors),
        "tray_colors": list(session.tray_colors),
        "round_mappings": session.round_mappings,
        "samples": [sample.to_dict() for sample in session.samples],
    }


def _report_meta(session: CompensationSession) -> dict[str, Any]:
    """会话报告 meta（issue #783 提为模块级纯函数，原服务 ``_report_meta``）：
    不写会话字段，``last_verdict`` 由调用方按 ``meta["verify_verdict"]`` 显式回写。"""
    accepted = [s for s in session.samples if s.status == "ok" and s.deviation is not None]
    magnitudes = [s.deviation.magnitude_mm for s in accepted]
    dx_values = [s.deviation.dx_mm for s in accepted]
    dy_values = [s.deviation.dy_mm for s in accepted]
    verify_verdict = None
    if session.mode == "verify" and magnitudes:
        verify_verdict = {
            "per_block_limit_mm": VERIFY_PER_BLOCK_LIMIT_MM,
            "mean_limit_mm": VERIFY_MEAN_LIMIT_MM,
            "max_mm": max(magnitudes),
            "mean_mm": sum(magnitudes) / len(magnitudes),
            "passed": max(magnitudes) < VERIFY_PER_BLOCK_LIMIT_MM
            and sum(magnitudes) / len(magnitudes) < VERIFY_MEAN_LIMIT_MM,
        }
    warnings: list[str] = []
    if session.mode == "learn":
        accepted_count = sum(1 for s in accepted if s.accepted)
        if accepted_count < MIN_ACCEPTED_SAMPLES:
            warnings.append(f"生效样本仅 {accepted_count} 条（< {MIN_ACCEPTED_SAMPLES}），经验不可靠，建议加轮")
        if magnitudes and sum(magnitudes) / len(magnitudes) > LARGE_RESIDUAL_MM:
            warnings.append(
                f"残余偏置均值 {sum(magnitudes) / len(magnitudes):.2f}mm 异常大，"
                "建议重做六自由度校正（补偿层吃不掉的可能是残余 roll/pitch 倾斜）"
            )
    return {
        "mode": session.mode,
        "rounds": session.rounds_total,
        "block_colors": list(session.block_colors),
        "tray_colors": list(session.tray_colors),
        "round_mappings": session.round_mappings,
        "verify_verdict": verify_verdict,
        "warnings": warnings,
        "axis_spread": {
            "std_dx_mm": _std(dx_values),
            "std_dy_mm": _std(dy_values),
        },
        # 抓取角耦合回归只在此算一次（含 np.linalg.lstsq）：report.txt 文本与
        # 结构化留存同源共享，避免收尾期对同一批样本重复拟合（issue #282）；
        # 回归通道消费落盘 dict 形态，经 to_dict 单点取数（issue #399）
        "regression": grip_angle_regression([sample.to_dict() for sample in session.samples]),
        "learn_note": None if session.mode == "verify" else "学习模式：轮内前期样本带收敛前残差，验收应另跑验证模式",
    }


__all__ = [
    "CompensationSession",
    "CompensationSessionError",
    "CompensationStage",
    "PlaceBlockDeps",
    "PlaceBlockFlow",
    "PlacementCompensationSnapshot",
    "PlacementCompensationService",
    "grip_angle_regression",
    "observe_board_in_session",
]
