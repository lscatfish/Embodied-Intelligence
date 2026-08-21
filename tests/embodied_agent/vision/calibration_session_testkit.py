"""标定会话共享 I/O 替身（issue #682）：HomographySweep 与 PlaneCalibration 会话测试共用。

test_homography_sweep.py 与 test_plane_session.py 原各自复刻的会话装配替身
（FakeRobot / FakeWaypoints / FakePlacementMotion / FakeMotionManager / FakeVision /
FakeContext）收敛至此唯一定义。替身只伪造 I/O（位姿读写、拍照留痕、运动下发
委托 FakeRobot），位姿合成走 robot_protocol 原语，不复刻生产公式。

缺省点位映射取 plane 版语义（TARGET_AREA_OBS → flange_pose()，即相机模型基准
位姿族）；sweep 场景的观察位是 SWEEP_OBS（#632 可达性场景几何，两文件原取值
本就不同），由 test_homography_sweep.py 构造 FakeWaypoints 时显式注入映射——
缺省不带场景值，场景侧显式传。命名同 step_testkit 先例（pytest 不采集非 test_* 文件）。
"""

from __future__ import annotations

from camera_model_testkit import flange_pose

from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS
from robot_protocol.pose import RobotPose

# 源区台面观察位（两文件原同值，随 testkit 单一定义）
SOURCE_OBS = RobotPose(0.28, 0.30, 0.55, *flange_pose().quaternion)

# 缺省点位映射（plane 版语义）：TARGET 主观察位 = 相机模型基准位姿族
_WAYPOINTS = {
    TARGET_AREA_OBS: flange_pose(),
    SOURCE_AREA_OBS: SOURCE_OBS,
}


class FakeRobot:
    """状态驱动的机械臂 fake：move_to/goto_waypoint 改当前位姿，get_pose 读回。"""

    def __init__(self, pose: RobotPose | None = None):
        self.pose = pose if pose is not None else flange_pose()
        self.moves: list[RobotPose] = []

    async def get_pose(self) -> RobotPose:
        return self.pose

    async def move_to(self, pose: RobotPose, speed_gear=None) -> bool:
        self.pose = pose
        self.moves.append(pose)
        return True

    async def goto_waypoint(self, name: str, speed_gear=None) -> bool:
        self.pose = _WAYPOINTS.get(name) or flange_pose()
        return True

    async def go_home(self, speed_gear=None) -> bool:
        return True


class FakeWaypoints:
    """点位查询 fake：get/list_all 委托注入映射（缺省 = 模块级 _WAYPOINTS）。"""

    def __init__(self, mapping: dict | None = None):
        self._mapping = _WAYPOINTS if mapping is None else mapping

    def get(self, name: str):
        return self._mapping.get(name)

    def list_all(self) -> dict:
        return dict(self._mapping)


class FakePlacementMotion:
    """PlacementMotion fake：只伪造 jog_translation I/O（相对平移），委托 FakeRobot。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot

    async def jog_translation(self, dx: float, dy: float, dz: float) -> bool:
        pose = self._robot.pose
        return await self._robot.move_to(RobotPose(pose.x + dx, pose.y + dy, pose.z + dz, *pose.quaternion))


class FakeMotionManager:
    """运动边界 fake（两会话超集）：start_homography 返回 self（move_sweep /
    return_to_base 均委托 FakeRobot.move_to），start_placement 返回 FakePlacementMotion。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot

    async def start_homography(self):
        return self

    async def start_placement(self):
        return FakePlacementMotion(self._robot)

    async def return_to_base(self, pose) -> bool:
        return await self._robot.move_to(pose)

    async def move_sweep(self, pose) -> bool:
        return await self._robot.move_to(pose)


class FakeVision:
    """拍照 fake：capture_task_card 留痕计数并返回固定路径。"""

    def __init__(self, image_path: str):
        self.image_path = image_path
        self.captures = 0

    async def capture_task_card(self) -> str:
        self.captures += 1
        return self.image_path


class FakeContext:
    """会话上下文 fake：只包 vision。"""

    def __init__(self, vision):
        self.vision = vision
