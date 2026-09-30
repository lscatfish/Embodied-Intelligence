# SPDX-License-Identifier: Apache-2.0
"""任务二显式步骤状态模型（工包 E，issue #1814）。

单步装配（tray 入槽 / stack 叠放）的执行状态显式化：动作序列
（sequence.py）间不靠隐式实例变量互相取数，全部数据挂 ``AssemblyStepState``
显式传递；异常时以 phase 留痕，恢复编排（工包 F）据此判断机械臂当前
处于什么阶段（是否持块、是否已释放）。

本模块同时承载单步结果三类型（``PlacementConfirmation`` / ``AssemblyStepFailure``
/ ``AssemblyStepResult``，工包 E 自 step.py 迁入——结果类型也是模型，序列与
执行器共同消费；step.py re-export 保持既有 import 路径不变）与恢复域类型
（``RecoveryDisposition`` / ``RecoveryOutcome``，工包 F issue #1815——恢复
协调的处置结论，任务层据此派生 ``automatic_recovery_allowed`` /
``requires_reset``）。
本模块零 I/O：只承载状态结构与从 C 工包基准类型的派生读取。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TYPE_CHECKING

from embodied_agent.vision.surface_geometry import OriginReference

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import BoardAbortReason, PlacementRecord
    from embodied_agent.ai.models import AssemblyTask
    from embodied_agent.robot.placement.math import CarriedOrientation
    from embodied_agent.vision.service import VisionSelectionResult
    from embodied_agent.vision.surface_geometry import SurfaceMeasurement, TaskGeometry


class AssemblyPhase(StrEnum):
    """单步命令执行阶段（命令视角，非吸盘传感器状态，工包 E）。

    进入 pick 前先标 ``pick_in_progress``；pick 完成且 GETPOSE 成功才记
    ``carried``；进入 place 前标 ``place_in_progress``；place 返回成功只证明
    指令执行（实际结果须视觉复检），随后 ``released`` → 复检完成 ``rechecked``。
    """

    BEFORE_PICK = "before_pick"
    PICK_IN_PROGRESS = "pick_in_progress"
    CARRIED = "carried"
    PLACE_IN_PROGRESS = "place_in_progress"
    RELEASED = "released"
    RECHECKED = "rechecked"


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


class RecoveryDisposition(StrEnum):
    """单步异常后的物理处置结论（工包 F，issue #1815）。

    「物体已脱离工具」与「装配合格」是不同事实，不合并：released_at_target
    可以同时是装配 failed（偏位）——保守占用目标并继续独立步骤，不因精度
    不合格要求持块复位。
    """

    RETURNED = "returned"  # 已归还原位（归还后 SOURCE_BLOCK 表面复检通过）
    NOT_PICKED = "not_picked"  # 原位原块仍在：未拾取（或已落回），无持块
    RELEASED_AT_TARGET = "released_at_target"  # 已证明脱离工具且落点有证据（可能偏位）
    FAILED = "failed"  # 恢复穷尽/证据不足：本步记失败继续整卡（ADR 0030，业务路径不再停机）
    HALTED = "halted"  # 停止：保留吸盘状态——仅硬故障/在途位置未知等物理安全域保留


@dataclass(frozen=True)
class RecoveryOutcome:
    """一次恢复协调的结论（工包 F，issue #1815）：处置 + 原因 + 图像证据。"""

    kind: RecoveryDisposition
    reason: str
    image_paths: tuple[str, ...] = ()


class AssemblyStepFailure(Enum):
    """可预期的单步失败，策略由上层任务决定。"""

    TRAY_OCCUPIED = "tray_occupied"
    BLOCK_NOT_FOUND = "block_not_found"
    TRAY_NOT_FOUND = "tray_not_found"
    PLACEMENT_FAILED = "placement_failed"
    # 板位姿跟随裁决中止（issue #273）：误识别现形 / 位姿不可重建，不放置不毒化
    TRAY_POSE_UNCERTAIN = "tray_pose_uncertain"
    # 源块本局已使用（工包 E）：九块各色一块，步骤结果与放置记录共同判定
    BLOCK_CONSUMED = "block_consumed"
    # 承载块无已验证槽关系（工包 E）：同色入槽旧口径不冒充，须 S+H 证据 confirm_support
    SUPPORT_UNCONFIRMED = "support_unconfirmed"
    # 承载块顶已被叠放占用（工包 E，attempted 即占用）
    SUPPORT_OCCUPIED = "support_occupied"
    # 抓取前承载现拍不可见（工包 E）
    SUPPORT_NOT_FOUND = "support_not_found"
    # 叠放/等高路径需要任务几何，当前接线不支持（VM 后端或未标定，工包 E）
    SURFACE_BACKEND_UNAVAILABLE = "surface_backend_unavailable"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果（失败判定 = failure is not None）。"""

    task: AssemblyTask
    block_selection: VisionSelectionResult | None = None
    tray_selection: VisionSelectionResult | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：BoardAbortReason 枚举成员（issue #390 枚举化）
    abort_reason: BoardAbortReason | None = None
    # 本步是否经历视觉搜索恢复（issue #1809 报告逐步状态用；tray 侧 reobserve / block 侧 find_missing_block）
    recovered: bool = False
    # 复检/承载再测证据帧路径（工包 E 评审修复 SP-3，有序去重前的原始序）：
    # S+H / S+2H 复检帧与持块承载再测帧——GUI/报告排查叠放失败时可见落盘帧
    recheck_image_paths: tuple[str, ...] = ()
    # 执行状态回填（工包 F）：释放后复检失败的深查取 phase/origin/recheck 证据
    state: "AssemblyStepState | None" = None


@dataclass(frozen=True)
class PickOrigin:
    """抓取前源区原位基准（工包 E）：唯一持有 C 的 OriginReference。

    颜色/位置/角度/图像字段一律从 reference 派生读取（property），
    禁止第二份独立赋值——原位检查（origin_inspection）只认 reference 契约。
    """

    reference: OriginReference

    @property
    def color(self) -> str:
        return self.reference.color

    @property
    def position(self) -> tuple[float, float]:
        return self.reference.center_xy_m

    @property
    def angle_deg(self) -> float:
        return self.reference.angle_deg

    @property
    def image_path(self) -> str:
        return self.reference.image_path


@dataclass
class AssemblyStepState:
    """一次装配步骤的显式执行状态（工包 E）：动作序列的唯一数据载体。

    - ``geometry``：本步冻结的任务几何（等高路径；VM 兼容路径为 None）；
    - ``source_selection`` / ``target_selection``：源块/目标定位选择结果；
    - ``support_record``：stack 步预检得到的承载资格记录（tray 步为 None）；
    - ``origin``：抓取前源区原位基准（pick 前写入）；
    - ``carried_orientation``：持块姿态（pick 完成 + GETPOSE 成功后写入）；
    - ``phase``：命令执行阶段（异常留痕，工包 F 消费）；
    - ``outcome``：单步业务结果（序列收口时写入；异常时保持 None）；
    - ``recheck_measurement``：放置后复检测量留痕（工包 F）——释放后深查的
      落点证据帧（failure 类别区分「检出但位置不合格」与「未检出/层不明」）；
    - ``recovery``：恢复协调结论（工包 F）——深查/归还处置留痕，
      ``automatic_recovery_allowed``/``requires_reset`` 据此派生。
    """

    task: AssemblyTask
    geometry: TaskGeometry | None = None
    source_selection: VisionSelectionResult | None = None
    target_selection: VisionSelectionResult | None = None
    support_record: PlacementRecord | None = None
    origin: PickOrigin | None = None
    carried_orientation: CarriedOrientation | None = None
    phase: AssemblyPhase = AssemblyPhase.BEFORE_PICK
    outcome: AssemblyStepResult | None = None
    recheck_measurement: "SurfaceMeasurement | None" = None
    recovery: "RecoveryOutcome | None" = None


__all__ = [
    "AssemblyPhase",
    "AssemblyStepFailure",
    "AssemblyStepResult",
    "AssemblyStepState",
    "PickOrigin",
    "PlacementConfirmation",
    "RecoveryDisposition",
    "RecoveryOutcome",
]
