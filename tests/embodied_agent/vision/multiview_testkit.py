# SPDX-License-Identifier: Apache-2.0
"""多目高度测量测试替身（issue #1332 L1）：合成世界 + I/O 边界 fake。

世界真值用 camera_model_testkit 的 cv2 独立 oracle 正向投影渲染像素候选
（不复制生产解算）；fake 只伪造 robot/vision/motion 的 I/O 边界，行为注入
（漏检/噪声/移动/多候选/采集异常）按帧脚本驱动。canonical 请求实例由
``make_instance`` 单点构造（#1360 入口改为调用方提供实例，测试断言结果
instance_id 恒等于它）。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera_model_testkit import ANCHOR_TOUCH, CUP_OFFSET, project, synthetic_model  # noqa: E402

from embodied_agent.agent.observation.models import BlockObservation  # noqa: E402
from embodied_agent.vision.models import BlockFrameDetections, ColorCandidate  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402

# 合成场景常数（与 testkit 同源）
TABLE_TOUCH = 0.09
STATION_MAIN = "station_main"
STATION_FAR = "station_far"
STATION_SIDE = "station_side"

STATION_POSES: dict[str, RobotPose] = {
    STATION_MAIN: RobotPose(0.30, -0.25, 0.60, 0.05, 0.02, -0.71, 0.70),
    STATION_FAR: RobotPose(0.30, -0.45, 0.60, 0.05, 0.02, -0.71, 0.70),
    STATION_SIDE: RobotPose(0.10, -0.25, 0.60, 0.05, 0.02, -0.71, 0.70),
}


@dataclass
class SyntheticBlock:
    """世界真值方块：中心 XY（米）、顶面接触高度（米）、顶面边长（mm）。"""

    x: float
    y: float
    contact_z: float
    size_mm: float
    angle_deg: float = 0.0


def make_instance(
    block: SyntheticBlock,
    *,
    color: str = "RED",
    instance_id: str = "obs-inst-0001",
    center_xy_m: tuple[float, float] | None = None,
) -> BlockObservation:
    """构造 canonical 请求实例（调用方提供，多目入口消费；#1360）。

    测试断言结果 instance_id 恒等于它（多目内部不生成/不换身份）。center_xy_m
    缺省取真值块中心（测量身份的位置提示）；传 None 模拟无位置先验。
    """
    if center_xy_m is None:
        center_xy_m = (block.x, block.y)
    return BlockObservation(
        instance_id=instance_id,
        color=color,
        size_mm=block.size_mm,
        center_xy_m=center_xy_m,
        top_contact_z_m=None,
        angle_deg=block.angle_deg or None,
        region_roles=(),
        evidence_ids=(),
    )


def block_detections(
    block: SyntheticBlock, capture_pose: RobotPose, *, noise_px: float = 0.0, color: str = "RED"
) -> ColorCandidate:
    """把真值方块渲染为一帧像素候选 ColorCandidate（oracle 正向投影，含四角）。

    quality 置 None——替身只伪造 I/O 边界，不复刻生产 quality 派生数学。
    """
    half = block.size_mm / 2000.0
    theta = np.radians(block.angle_deg)
    cos_t, sin_t = np.cos(theta), np.sin(theta)
    corners_local = [(-half, -half), (half, -half), (half, half), (-half, half)]
    physical = np.array(
        [
            [block.x + cx * cos_t - cy * sin_t, block.y + cx * sin_t + cy * cos_t, block.contact_z - CUP_OFFSET]
            for cx, cy in corners_local
        ]
    )
    center_physical = np.array([[block.x, block.y, block.contact_z - CUP_OFFSET]])
    flange = (capture_pose.x, capture_pose.y, capture_pose.z)
    center_pixel = project(center_physical, flange)[0]
    corner_pixels = project(physical, flange)
    # 固定方向偏移（确定性注入：noise_px 即中心像素偏移量，沿 u 轴）
    offset = np.array([noise_px, 0.0]) if noise_px else np.zeros(2)
    return ColorCandidate(
        color=color,
        center_px=(float(center_pixel[0] + offset[0]), float(center_pixel[1] + offset[1])),
        corners_px=tuple((float(px[0]), float(px[1])) for px in corner_pixels),
        area_px=float(block.size_mm**2),
        angle_deg=block.angle_deg,
        quality=None,
    )


class FakeMultiviewRobot:
    """机器人替身：跟随运动指令更新当前位姿，get_pose 返回实测位姿。"""

    def __init__(self, pose: RobotPose):
        self.pose = pose
        self.pose_reads = 0

    async def get_pose(self) -> RobotPose:
        self.pose_reads += 1
        return self.pose


class FakeMultiviewMotion:
    """运动替身：goto 站位/归中微移都更新 robot 位姿并留痕。"""

    def __init__(self, robot: FakeMultiviewRobot, stations: dict[str, RobotPose]):
        self._robot = robot
        self._stations = stations
        self.gotos: list[str] = []
        self.centered_moves: list[RobotPose] = []

    def station_pose(self, waypoint: str) -> RobotPose | None:
        return self._stations.get(waypoint)

    async def goto_station(self, waypoint: str) -> None:
        self.gotos.append(waypoint)
        pose = self._stations.get(waypoint)
        if pose is not None:
            self._robot.pose = pose

    async def move_centered(self, pose: RobotPose, *, area: str) -> None:
        self.centered_moves.append(pose)
        self._robot.pose = pose


@dataclass
class CaptureScript:
    """逐帧行为注入（每次 capture_block_frame 消耗一条，耗尽后正常渲染）。"""

    steps: list[dict] = field(default_factory=list)
    calls = 0

    def pop(self) -> dict:
        self.calls += 1
        if self.steps:
            return self.steps.pop(0)
        return {}


class FakeMultiviewVision:
    """视觉替身：按世界真值渲染像素候选（多目服务消费的 I/O 边界）。"""

    def __init__(
        self,
        blocks: list[SyntheticBlock],
        *,
        script: CaptureScript | None = None,
        table_touch_z: float | None = TABLE_TOUCH,
        image_root: str = "/tmp/multiview-images",
    ):
        self._blocks = blocks
        self._script = script or CaptureScript()
        self._table_touch_z = table_touch_z
        self._image_root = image_root
        self.captures = 0

    def effective_model(self):
        return synthetic_model()

    def table_plane_touch_z(self) -> float | None:
        return self._table_touch_z

    async def capture_block_frame(self, color: str, capture_pose: RobotPose, *, waypoint: str) -> BlockFrameDetections:
        self.captures += 1
        action = self._script.pop()
        if action.get("raise"):
            raise action["raise"]
        if action.get("miss"):
            return BlockFrameDetections(
                image_path=f"{self._image_root}/miss.jpeg",
                captured_at="2026-09-03T00:00:00Z",
                capture_pose=capture_pose,
            )
        if "move_to" in action:
            for block in self._blocks:
                block.x, block.y = action["move_to"]
        detections = [
            block_detections(block, capture_pose, noise_px=action.get("noise_px", 0.0)) for block in self._blocks
        ]
        if "extra_candidate" in action:
            ghost = SyntheticBlock(
                action["extra_candidate"][0], action["extra_candidate"][1], self._blocks[0].contact_z, 30.0
            )
            detections.append(block_detections(ghost, capture_pose))
        return BlockFrameDetections(
            image_path=f"{self._image_root}/{self.captures}.jpeg",
            captured_at=f"2026-09-03T00:00:{self.captures:02d}Z",
            capture_pose=capture_pose,
            detections=tuple(detections),
        )


def make_rig(
    blocks: list[SyntheticBlock],
    *,
    script: CaptureScript | None = None,
    table_touch_z: float | None = TABLE_TOUCH,
    stations: dict[str, RobotPose] | None = None,
) -> tuple[FakeMultiviewRobot, FakeMultiviewVision, FakeMultiviewMotion]:
    """组装 (robot, vision, motion) 替身三元组（station 位姿默认表可覆盖）。"""
    station_poses = dict(STATION_POSES) if stations is None else stations
    robot = FakeMultiviewRobot(station_poses[STATION_MAIN])
    vision = FakeMultiviewVision(blocks, script=script, table_touch_z=table_touch_z)
    motion = FakeMultiviewMotion(robot, station_poses)
    return robot, vision, motion


def measured_model():
    """合成全局相机模型（与替身 effective_model 同源）。"""
    return synthetic_model()


# 便捷常量：锚定接触高度（testkit）
ANCHOR = ANCHOR_TOUCH
