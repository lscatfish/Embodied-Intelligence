# SPDX-License-Identifier: Apache-2.0
"""任务二装配域动作值对象与恢复结果模型（#1399，单一模型位置）。

装配域的数据契约（不可变值对象）集中在本模块唯一定义处：抓取原位
``PickOrigin``、携带复核结果 ``CarriedRecheck``/``CarriedState``（#1398 由
step.py 收敛至此，语义不变）与携带失败恢复结果 ``RecoveryOutcome``。step.py
只消费本模块的模型，不在模块内散落第二份定义（同一功能禁止重复实现）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from embodied_agent.vision.models import BlockMeasurement, TrayObject
from robot_protocol.pose import RobotPose


@dataclass(frozen=True)
class PickOrigin:
    """抓取原位（#1399，不可变）：抓取时刻源区最新 XY/yaw/支撑平面/拍照位姿/
    快照与平面与高度 revision/证据。

    用于携带复核失败达到上限后的恢复链：原位优先放回（哪里拿的放哪里）、
    原位不可用则预配置安全释放位。``support_plane`` 现只支持 ``table``
    （自由块支撑面 = 台面接触基准，#1340 §二）；``plane_revision`` /
    ``height_revision`` 是抓取时刻的档案版本，恢复时据此校验平面/高度未重标定
    或重测（与当前不一致 = 旧坐标/旧高度作废，禁止在未知位置释放）。
    """

    instance_id: str
    xy_m: tuple[float, float]
    angle_deg: float
    support_plane: Literal["table"]
    capture_pose: RobotPose
    snapshot_revision: int
    plane_revision: int
    height_revision: int
    evidence_ids: tuple[str, ...]


class CarriedState(StrEnum):
    """目标侧携带复核的携带状态（#1338 §6；#1399 收敛定义于本模块）。

    CONFIRMED=明确持有（目标侧照片可见被携带块）；UNCONFIRMED=无法确认
    （遮挡/质量不足，无法证明掉落）——保守视为持有走原位放回。「明确掉落」不在
    本枚举（#1399 评审 P3-1 移除死成员）：由恢复链源区恢复帧判定给出
    ``RecoveryOutcome(kind="dropped")``，见 step 恢复链。
    """

    CONFIRMED = "confirmed"
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class CarriedRecheck:
    """目标侧携带复核结果：刷新后的放置目标 + 携带状态（tray/block 同构）。

    只判位置与携带状态，不重测高度（#1340 §六.2）：叠放路径刷新承载顶面测量
    （高度沿用步骤快照槽底基准 + 承载块高），入槽路径刷新目标托盘；携带状态
    由目标侧照片是否可见被携带块决定（#1338 §6：可见 = CARRIED_CONFIRMED，
    不可见 = CARRIED_UNCONFIRMED——保持抬升不释放）。``evidence_ids`` 为本次
    复核观察帧证据（#1400：携带未确认/换点失败上报失败统计时透传，证据链闭环）。
    """

    target: TrayObject | BlockMeasurement
    carried: CarriedState
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecoveryOutcome:
    """抓取成功后失败收口的恢复结果（#1399/#1335 终审 Spec P2-1）：原位放回/安全
    释放/明确掉落/未恢复。

    - ``returned_to_origin``：原位放回成功（保留同一 instance_id 与有效块高，
      只发布新的位置/轨迹 revision，不建立任何放置关系）；
    - ``recovery_released``：安全释放位释放（RECOVERY_RELEASED 语义，不调用
      record_block_on_slot/record_block_on_block，不建立任何放置关系）；
    - ``dropped``：明确掉落（块已不在吸盘上），不做任何放回/释放动作，实例
      连续性失效；
    - ``not_recovered``：原位与全部安全释放位都不可用（或高度/平面 revision
      已失效），按现有失败语义收口，``failure_code`` 给出明确失败码，绝不在
      未知位置释放。

    ``xy_m``/``z_m`` 为实际释放/落回的世界坐标（dropped/not_recovered 为
    None）；``instance_id`` 为恢复涉及的被携带实例（原位放回/安全释放 = 身份
    连续性保留的同一实例；dropped = 身份失效的实例）；``evidence_ids`` 为恢复
    观察帧证据；``failure_code`` 为 not_recovered 时的细分失败码（字面量即日志/
    报告口径），``cause`` 为收口时保留的最近一次候选释放失败细分（#1399 评审
    P2-2：安全位逐候选循环的全不可用收口不丢根因——failure_code=
    no_safe_release_spot 聚合 + cause=最后候选的 release_failed/
    recovery_target_failed 等；无候选释放尝试时为 None）。``snapshot_revision``
    为恢复观察帧的快照 revision（#1400：workspace 记录恢复状态时留痕，与实例
    轨迹 revision 同序列——原位放回「只发布新的位置/轨迹 revision」的轨迹侧
    锚点；恢复链构造处填充，记录恢复前未知为 None）。
    """

    kind: Literal["returned_to_origin", "recovery_released", "dropped", "not_recovered"]
    instance_id: str | None = None
    xy_m: tuple[float, float] | None = None
    z_m: float | None = None
    evidence_ids: tuple[str, ...] = ()
    failure_code: str | None = None
    cause: str | None = None
    snapshot_revision: int | None = None


__all__ = ["CarriedRecheck", "CarriedState", "PickOrigin", "RecoveryOutcome"]
