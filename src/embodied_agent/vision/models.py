# SPDX-License-Identifier: Apache-2.0
"""视觉检测结果数据类（面向对象：物体携带绝对坐标与抓取/放置目标解算）。

多目高度数据契约（issue #1332 / ADR 0029/0030）：BlockObservationFrame 是
一帧顶面中心观测的不可变证据，HeightQuality 是质量闸指标束，BlockMeasurement
是逐实例高度测量结果（顶面接触 Z 为主真值，物理块高仅在台面基准可靠时派生）。

观察数据契约（issue #1333）：ColorCandidate/ObservationSite/TaskCardPrecheck/
TraySlotObservation/BlockObservation 为分类输出值对象，ObservationSnapshot 是
一次采图的不可变快照（后续检测消费同一原图与拍摄位姿）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from embodied_agent.robot.placement.math import PickTarget
from robot_protocol.pose import RobotPose


@dataclass
class VisionObject:
    """视觉检测到的物体（绝对坐标系，机器人基坐标系，米；角度：世界系逆时针正 = Rz 约定，度）。

    两检测后端（VM / OpenCV）在适配器内完成"拍照 → 检测 → 绝对坐标解算"，
    输出同构的绝对坐标 VisionObject：
    - VM 后端：协议解析得相机系 mm，适配器按拍照位姿 + 偏移(mm→m) + 相机→吸盘平移解算为基坐标米；
      角度在协议层已取反为世界系逆时针正。
    - OpenCV 后端：homography 得世界系 mm，适配器转米；transform_angle 输出世界系逆时针
      规范角（正方形 mod 90° 折叠到 [-45°,45°)，issue #261：消灭 w/h 交换跳变）。

    capture_pose：拍照那一刻的机器人位姿（检测时由 VisionService 记录），
    供抓取/放置位姿合成提供 Rx/Ry 姿态基准（放置时 Rz 亦取其 rz）。
    见 docs/design/coordinate-system.md。
    """

    x: float  # 绝对坐标 x（米）
    y: float  # 绝对坐标 y（米）
    z: float = 0.0  # 目标面接触高度（米）：OpenCV=解算平面存档（杯尖触到该面时的法兰 Z），VM=work_z
    angle: float = 0.0  # 世界系逆时针正（度）
    capture_pose: RobotPose | None = None

    def _require_capture_pose(self) -> None:
        if self.capture_pose is None:
            raise ValueError("capture_pose 未记录，无法合成抓取/放置位姿（应通过 VisionService 检测获取）")


@dataclass
class BlockObject(VisionObject):
    """源区方块（物块实例，issue #1332 / ADR 0029）。

    颜色只是实例属性，不是唯一身份；单帧检测的 z 是解算平面（台面存档）
    的接触高度，不是本块高度——块高/顶面接触高度只能来自多目测量
    （top_contact_z_m 系字段），未测量时为 None，消费方不得把 z 当块高用。
    """

    color: str = ""
    instance_id: str = ""  # 会话实例身份（多目测量后填充；单帧检测为空）
    size_mm: float | None = None  # 顶面规格（规格类型表；None = 未按颜色解析）
    top_contact_z_m: float | None = None  # 顶面接触高度（多目三角化；未测量 None）
    top_world_z_m: float | None = None  # 顶面世界 Z（有独立转换链才输出，否则 None）
    height_m: float | None = None  # 物理块高（台面基准可靠时派生；未测量 None）
    quality: HeightQuality | None = None  # 多目测量质量闸（未测量 None）

    def to_pick_target(self) -> PickTarget:
        """产出抓取目标（绝对坐标 + 方块角度）；完整位姿由机器人服务合成。"""
        self._require_capture_pose()
        return PickTarget(x=self.x, y=self.y, z=self.z, angle_deg=self.angle, capture_pose=self.capture_pose)


@dataclass
class TrayObject(VisionObject):
    """目标托盘色块。

    z 语义：槽面接触高度（存档平面，issue #1332 平面基准）。放置下压深度 =
    槽面接触 + 被放置实例自己的实际高度（逐实例多目测量，不再有全局块高），
    由 VisionService.build_place_in_slot_target 单点组装。
    """

    color: str = ""

    def to_place_target(self) -> PickTarget:
        """产出放置目标（绝对坐标）；完整位姿由机器人服务合成（保持拍照位姿态）。"""
        self._require_capture_pose()
        return PickTarget(x=self.x, y=self.y, z=self.z, angle_deg=self.angle, capture_pose=self.capture_pose)


@dataclass(frozen=True)
class BlockObservationFrame:
    """一帧物块顶面中心观测（多目静止窗口内的不可变证据，issue #1332）。

    center_px 是主对应点（原始畸变域像素）；corners_px 只辅助方向、遮挡与
    质量判断。capture_pose 必须是曝光时刻附近的实测法兰位姿（非命令目标）。
    """

    frame_id: str
    image_path: str
    captured_at: str
    capture_pose: RobotPose
    color: str
    size_mm: float
    center_px: tuple[float, float]
    corners_px: tuple[tuple[float, float], ...]
    detection_quality: float | None
    angle_deg: float | None = None  # 当帧顶面规范角（正方形 90° 对称，[-45°,45°)）
    waypoint: str = ""  # 拍照站位名（颜色档案上下文）


@dataclass(frozen=True)
class BlockFrameDetections:
    """一次拍照的方块像素候选（不解算世界坐标与高度，issue #1332 多目消费入口）。

    detections 为像素域 ColorCandidate 候选（issue #1333 强类型出口）；
    三维解算统一由多目服务经相机模型射线三角化完成。
    """

    image_path: str
    captured_at: str
    capture_pose: RobotPose
    detections: tuple[ColorCandidate, ...] = ()


@dataclass(frozen=True)
class HeightQuality:
    """多目高度质量闸指标束（issue #1332 决议 20）。

    status：valid=过闸可执行；insufficient=帧数/基线不足；inconsistent=静止
    或一致性不通过；unresolved=失败次数达上限（高度未确定）。任一非 valid
    状态不得进入抓取、入槽或叠放。
    """

    status: Literal["valid", "insufficient", "inconsistent", "unresolved"]
    frame_count: int = 0
    discarded_frame_count: int = 0
    failure_count: int = 0
    lateral_baseline_mm: float = 0.0
    parallax_deg: float = 0.0
    reprojection_rms_px: float = 0.0
    max_ray_residual_mm: float = 0.0
    track_spread_mm: float = 0.0
    condition_number: float = 0.0


@dataclass(frozen=True)
class BlockMeasurement:
    """一次逐实例多目高度测量结果（issue #1332 / ADR 0030）。

    top_contact_z_m 是当前实例的主高度真值（多目三角化顶面中心接触高度）；
    height_m 仅在台面接触基准可靠时由「顶面 − 台面」派生；top_world_z_m 仅在
    有独立接触→世界 Z 转换时输出（本仓库无该转换链，恒 None，不猜世界 Z）。
    xy_m/angle_deg/capture_pose 取联合三维结果与动作绑定帧（残差最小、光心
    最近、位姿完整的帧，不机械取最后一帧）。
    """

    instance_id: str
    color: str
    size_mm: float
    top_contact_z_m: float | None
    top_world_z_m: float | None
    height_m: float | None
    bound_frame_id: str | None
    quality: HeightQuality
    evidence_ids: tuple[str, ...] = ()
    xy_m: tuple[float, float] | None = None
    angle_deg: float | None = None
    capture_pose: RobotPose | None = None
    bound_image_path: str | None = None  # 动作绑定帧的原图（证据图来源）

    def require_executable(self, *, action: str) -> None:
        """执行前置检查：未过质量闸或高度缺失时显式拒绝（不静默降级）。"""
        if self.quality.status != "valid":
            raise ValueError(f"物块 {self.color} 高度测量未过质量闸（{self.quality.status}），禁止{action}")
        if self.top_contact_z_m is None or self.xy_m is None or self.capture_pose is None:
            raise ValueError(f"物块 {self.color} 高度测量结果不完整，禁止{action}")


@dataclass
class DetectResult:
    """一次检测命令的完整结果（VM 裸检测，调试用）。"""

    command: str
    objects: list[VisionObject] = field(default_factory=list)
    not_found: bool = False  # VM 返回零结果（BRANCH;0），与通信错误区分
    image_path: str = ""
    timestamp: str = ""


@dataclass(frozen=True)
class ColorCandidate:
    """OpenCV 颜色检测统一候选（观察数据契约，issue #1333）；不决定 block/tray_slot 归属。"""

    color: str  # 英文色名大写（RED/ORANGE/...）
    center_px: tuple[float, float]  # 像素中心
    corners_px: tuple[tuple[float, float], ...]  # 四角点（顺时针或检测器原生序）
    area_px: float  # 掩码像素面积
    angle_deg: float | None  # 检测方向角（度，可缺省）
    quality: float | None  # 检测质量 [0,1]（正方形门裕度派生，见 detector._square_quality；面积规格一致性归分类层）


@dataclass(frozen=True)
class ObservationSite:
    """物理观察点先验（观察数据契约，issue #1333）；先验非语义真值。"""

    site_id: str
    waypoint: str  # 示教点位名
    priority: int  # 越小越优先
    enabled: bool
    candidate_roles: tuple[str, ...]  # 候选角色先验："block_area"/"tray_area"/"task_card_1"/"task_card_2"


@dataclass(frozen=True)
class TaskCardPrecheck:
    """任务卡大模型预检结构化结果（观察数据契约，issue #1333）。"""

    matches_expected_task: bool
    visible: bool
    complete: bool
    readable: bool
    parseable: bool
    issues: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class TraySlotObservation:
    """槽观测（分类输出，观察数据契约，issue #1333）。"""

    slot_id: str  # "T_RED" 式英文缝键
    color: str  # 英文色名
    center_xy_m: tuple[float, float]
    frame_angle_deg: float | None
    source: Literal["direct_line", "direct_color", "propagated", "block_marker"]
    visible: bool
    line_quality: float | None
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class BlockObservation:
    """方块观测（分类输出，观察数据契约，issue #1333）；顶面规格只是尺寸不是高度。"""

    instance_id: str
    color: str
    size_mm: float  # 30/28，来自 robot_protocol.block_specs
    center_xy_m: tuple[float, float] | None
    top_contact_z_m: float | None
    angle_deg: float | None
    region_roles: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ObservationSnapshot:
    """一次采图的不可变快照（观察数据契约，issue #1333）；后续检测消费同一原图与拍摄位姿。"""

    session_id: str
    snapshot_revision: int
    site_id: str
    waypoint: str
    stage: str
    image_path: str
    captured_at: str
    capture_pose: RobotPose
    color_candidates: tuple[ColorCandidate, ...]
    tray_slots: tuple[TraySlotObservation, ...]
    blocks: tuple[BlockObservation, ...]
    task_card_precheck: TaskCardPrecheck | None
    evidence_ids: tuple[str, ...]
