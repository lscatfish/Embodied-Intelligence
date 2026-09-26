# SPDX-License-Identifier: Apache-2.0
"""标定会话共享 I/O 替身（issue #682）：HomographySweep 与 PlaneCalibration 会话测试共用。

test_homography_sweep.py 与 test_plane_session.py 原各自复刻的会话装配替身
（FakeRobot / FakeWaypoints / FakePlacementMotion / FakeMotionManager / FakeVision /
FakeContext）收敛至此唯一定义。替身只伪造 I/O（位姿读写、拍照留痕、运动下发
委托 FakeRobot），位姿合成走 robot_protocol 原语，不复刻生产公式。

缺省点位映射取 plane 版语义（TARGET_AREA_OBS → flange_pose()，即相机模型基准
位姿族）；sweep 场景的观察位是 SWEEP_OBS（#632 可达性场景几何，两文件原取值
本就不同），由 test_homography_sweep.py 构造 FakeWaypoints 时显式注入映射——
缺省不带场景值，场景侧显式传。命名同 step_testkit 先例（pytest 不采集非 test_* 文件）。

sweep 会话装配（FakeDetection / _config / _image_file / _make_service / _run_locate /
_run_to_review）原在 test_homography_sweep.py 内，issue #1811 焦距估计测试跨文件
复用其私有符号（#1811 评审 STD-P2-5 → #1821 收敛），随本 testkit 单点归位；plane/
tool 会话测试不消费这些装配，sweep 族测试（sweep/intrinsics/cancel）共享。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    ANCHOR_PLANE_PHYS,
    ANCHOR_TOUCH,
    CUP_OFFSET,
    FOCAL,
    consistent_detection,
    flange_pose,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.homography.sweep import HomographySweepService  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.colors import ZH_TO_EN  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

# 源区台面观察位（两文件原同值，随 testkit 单一定义）
SOURCE_OBS = RobotPose(0.28, 0.30, 0.55, *flange_pose().quaternion)

# 缺省点位映射（plane 版语义）：TARGET 主观察位 = 相机模型基准位姿族
_WAYPOINTS = {
    TARGET_AREA_OBS: flange_pose(),
    SOURCE_AREA_OBS: SOURCE_OBS,
}

# sweep 场景几何（原 test_homography_sweep.py / test_calibration_api.py 各自复刻，
# #672 期 3 随 testkit 收敛单点）：标定观察位（托盘区）须在 AUBO-i5 工作半径内
# 支撑 150mm 网格 × 3 档（issue #632 anchor 可达性硬闸：testkit 缺省观察位
# (0.30,-0.25,0.60) 下档 3 角点 0.96m 越界，故把观察位挪近基座并降高）。
# 锚定块顶面保持在观察位附近：issue #670 期 2 起 anchor 确认后扫点基准自动归中
# （无模型 fallback 下 sweep_base = 块世界 xy），网格围绕块铺开——块贴近观察位
# 才能让 150mm 网格 × 3 档整体可达。
SWEEP_OBS = RobotPose(0.20, -0.15, 0.50, *flange_pose().quaternion)
SWEEP_BLOCK_XY = (SWEEP_OBS.x + 0.01, SWEEP_OBS.y - 0.01)
SWEEP_ANCHOR_POSE = RobotPose(
    SWEEP_BLOCK_XY[0], SWEEP_BLOCK_XY[1], ANCHOR_PLANE_PHYS + CUP_OFFSET, *flange_pose().quaternion
)

# sweep 场景点位映射：TARGET 主观察位 = SWEEP_OBS（#632 可达性场景几何——档高/
# reference_pose/anchor 闸全消费该位姿，与缺省映射取值不同，场景侧显式注入）
SWEEP_WAYPOINTS = {
    TARGET_AREA_OBS: SWEEP_OBS,
    SOURCE_AREA_OBS: SOURCE_OBS,
}


def synthesize_tip_touch_poses(w_true: tuple[float, float]) -> dict[str, RobotPose]:
    """由已知杯尖偏心真值 w 合成双触两侧的触摸法兰位姿（issue #735 单点定义）。

    生产同口径构造：物理接触点 P = anchor 法兰 + Rz(rz)·w，两侧姿态 = 观察位
    rz ±45°（与 CupTipDualTouchStep 就位姿态同族）。tool 会话测试与 tool 路由
    测试共用——几何合成公式只此一份（同一功能禁止重复实现）。
    """
    rz0 = SWEEP_OBS.rz
    px = SWEEP_ANCHOR_POSE.x + math.cos(rz0) * w_true[0] - math.sin(rz0) * w_true[1]
    py = SWEEP_ANCHOR_POSE.y + math.sin(rz0) * w_true[0] + math.cos(rz0) * w_true[1]
    poses = {}
    for side, sign in (("pos", 1.0), ("neg", -1.0)):
        rz_i = rz0 + sign * math.pi / 4.0
        qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, rz_i)
        poses[side] = RobotPose(
            x=px - (math.cos(rz_i) * w_true[0] - math.sin(rz_i) * w_true[1]),
            y=py - (math.sin(rz_i) * w_true[0] + math.cos(rz_i) * w_true[1]),
            z=ANCHOR_TOUCH,
            qw=qw,
            qx=qx,
            qy=qy,
            qz=qz,
        )
    return poses


class FakeLogger:
    """日志 fake：收集 (action, message) 供归中/覆盖警告/强制发布断言。"""

    def __init__(self):
        self.entries: list[tuple[str, str]] = []

    def log(self, scope: str, action: str, message: str) -> None:
        self.entries.append((action, message))


class FakeRobot:
    """状态驱动的机械臂 fake：move_to/goto_waypoint 改当前位姿，get_pose 读回。

    grip/release 为 I/O 计数桩（块物理状态归 CarriedBlockRobot——需要斜角自检
    抓放舞步携带块物理的场景用该子类）。
    """

    def __init__(self, pose: RobotPose | None = None):
        self.pose = pose if pose is not None else flange_pose()
        self.moves: list[RobotPose] = []
        self.grips = 0
        self.releases = 0

    async def get_pose(self) -> RobotPose:
        return self.pose

    async def move_to(self, pose: RobotPose, speed_gear=None) -> bool:
        self.pose = pose
        self.moves.append(pose)
        return True

    async def move_line_to(self, pose: RobotPose, speed_gear=None) -> bool:
        """直线移动（movel，贴块直上/自检接触段）：替身同 move_to 口径——到位即成。"""
        return await self.move_to(pose, speed_gear)

    async def goto_waypoint(self, name: str, speed_gear=None) -> bool:
        self.pose = _WAYPOINTS.get(name) or flange_pose()
        return True

    async def go_home(self, speed_gear=None) -> bool:
        return True

    async def grip(self) -> bool:
        self.grips += 1
        return True

    async def release(self) -> bool:
        self.releases += 1
        return True


class CarriedBlockRobot(FakeRobot):
    """携带块物理世界替身（issue #1863 斜角自检场景）：块被吸住后随法兰刚体运动。

    - grip：记块中心相对当前法兰的偏移到工具系（Rz(−rz)·(块心−法兰)）与当时姿态；
    - release：块心 = 当前法兰 + Rz(rz)·工具系偏移，块朝向随（释放 rz − 抓取 rz）
      刚体旋转——这是「偏心块绕工具轴摆动」的物理事实输入（oracle），不是生产
      反解数学的复刻（生产 solve_world_offset 是它的逆运算）；
    - 检测侧（FakeDetection）经共享可变状态 block_xy/block_angle_deg 读到块新位。
    """

    def __init__(
        self,
        pose: RobotPose | None = None,
        block_xy: tuple[float, float] = SWEEP_BLOCK_XY,
        block_angle_deg: float = 0.0,
    ):
        super().__init__(pose)
        self.block_xy: list[float] = [block_xy[0], block_xy[1]]
        self.block_angle_deg = block_angle_deg
        self._held_offset_tool: tuple[float, float] | None = None
        self._held_rz = 0.0

    async def grip(self) -> bool:
        await super().grip()
        dx = self.block_xy[0] - self.pose.x
        dy = self.block_xy[1] - self.pose.y
        c, s = math.cos(-self.pose.rz), math.sin(-self.pose.rz)
        self._held_offset_tool = (c * dx - s * dy, s * dx + c * dy)
        self._held_rz = self.pose.rz
        return True

    async def release(self) -> bool:
        await super().release()
        if self._held_offset_tool is None:
            return True
        ox, oy = self._held_offset_tool
        c, s = math.cos(self.pose.rz), math.sin(self.pose.rz)
        self.block_xy = [self.pose.x + c * ox - s * oy, self.pose.y + s * ox + c * oy]
        self.block_angle_deg = self.block_angle_deg + math.degrees(self.pose.rz - self._held_rz)
        self._held_offset_tool = None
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
    move_selfcheck_line / lift_off_line / return_to_base 均委托 FakeRobot.move_to
    ——fake 无插值语义，movej/movel 之分在 flow 层锁），start_placement 返回
    FakePlacementMotion；calls 留痕方法名供舞步原语选择回归断言。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot
        self.calls: list[str] = []

    async def start_homography(self):
        return self

    async def start_placement(self):
        return FakePlacementMotion(self._robot)

    async def return_to_base(self, pose) -> bool:
        self.calls.append("return_to_base")
        return await self._robot.move_to(pose)

    async def move_sweep(self, pose) -> bool:
        self.calls.append("move_sweep")
        return await self._robot.move_to(pose)

    async def move_selfcheck_line(self, pose) -> bool:
        self.calls.append("move_selfcheck_line")
        return await self._robot.move_to(pose)

    async def move_selfcheck_rotate(self, pose) -> bool:
        self.calls.append("move_selfcheck_rotate")
        return await self._robot.move_to(pose)

    async def lift_off_line(self, pose) -> bool:
        self.calls.append("lift_off_line")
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


# ─── homography sweep 会话装配（#1821 自 test_homography_sweep 收敛）───

# 平面真值（接触高度）：槽底 = 锚定块顶 − 30mm；台面 = 0.09
SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR_TOUCH  # = 0.03

# 六槽印刷世界位置（85mm 间距，起点 x=0.42、y=−0.24；与 homography 会话同源口径）：
# 英文色 → 槽心，FakeDetection 与 test_plane_session 共同消费，槽距/起点只在此改一次
SLOT_CENTERS: dict[str, tuple[float, float]] = {en: (0.42 + 0.085 * i, -0.24) for i, en in enumerate(ZH_TO_EN.values())}


class FakeDetection:
    """检测 fake：按当帧臂位姿经投影 oracle 生成与生产数学自洽的像素。

    - 标定色（RED）：投影锚定块（固定世界位置，任意臂位姿）；
    - 槽色（非 RED）：在槽底平面铺六个 30mm 方块（固定世界位置）；
    - 掉检控制：fail_calls 集合内的调用序号返回空检。
    """

    def __init__(
        self, robot: FakeRobot, *, block_color: str = EN_RED, distortion=None, roll_deg: float = 0.0, cam_offset=None
    ):
        self._robot = robot
        self._block_color = ZH_TO_EN.get(block_color, block_color)
        self._distortion = distortion  # 可辨识性闸测试：None = 强畸变真值；零向量 = 无畸变观测（issue #670）
        self._roll_deg = roll_deg  # 相机绕光轴安装转角（issue #771 旋转安装场景）
        self._cam_offset = cam_offset  # 光心相对法兰偏移覆盖（issue #773 档间尺度场景）
        self.fail_calls: set[int] = set()
        self.calls = 0
        self._slot_squares = {
            en: (center, SLOT_FLOOR_TOUCH) for en, center in SLOT_CENTERS.items() if en != self._block_color
        }

    def detect(self, image, color, waypoint, *, policy=None):
        index = self.calls
        self.calls += 1
        color_en = ZH_TO_EN.get(color, color)
        pose = self._robot.pose
        if index in self.fail_calls:
            return ([], "calibrated")
        if color_en == self._block_color:
            # 块位姿经共享可变世界态读取（CarriedBlockRobot 抓放后块随刚体运动，
            # issue #1863）；普通 FakeRobot 无世界态 → 固定场景块（不模拟携带）
            block_xy = tuple(getattr(self._robot, "block_xy", None) or SWEEP_BLOCK_XY)
            block_angle = getattr(self._robot, "block_angle_deg", 0.0)
            # table 阶段以台面观察位调检测：块已挪到源区台面（顶 = 台面 + 块高）
            if waypoint == SOURCE_AREA_OBS:
                det = consistent_detection(
                    block_xy,
                    plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT,
                    pose=pose,
                    distortion=self._distortion,
                    roll_deg=self._roll_deg,
                    cam_offset=self._cam_offset,
                    angle_deg=block_angle,
                )
            else:
                det = consistent_detection(
                    block_xy,
                    plane_touch_z=ANCHOR_TOUCH,
                    pose=pose,
                    distortion=self._distortion,
                    roll_deg=self._roll_deg,
                    cam_offset=self._cam_offset,
                    angle_deg=block_angle,
                )
        elif color_en in self._slot_squares:
            center, plane = self._slot_squares[color_en]
            det = consistent_detection(
                center,
                plane_touch_z=plane,
                pose=pose,
                distortion=self._distortion,
                roll_deg=self._roll_deg,
                cam_offset=self._cam_offset,
            )
        else:
            return ([], "calibrated")
        return ([det], "calibrated")


def _config(**overrides) -> AppConfig:
    values = {
        "vision_backend": "opencv",
        "camera_focal_px": FOCAL,
        "camera_tier_raises_m": "0.0,0.05,0.10",
        "anchor_min_drop_m": 0.05,
        "image_dir": "./data/images",
        # 自检抓放 settle 归零（issue #1863）：真空时序是生产 I/O 语义，测试 fake
        # 即时生效，不真实等待（单测 <5s 纪律）
        "grip_settle_s": 0.0,
        "release_settle_s": 0.0,
    }
    values.update(overrides)
    return AppConfig(**values)


def _image_file(tmp_path, width: int = 1280, height: int = 960) -> str:
    """真实灰度 jpeg：finish 探相机分辨率读它（默认 1280×960）。"""
    path = tmp_path / "00_sweep.jpeg"
    cv2.imwrite(str(path), np.zeros((height, width), dtype=np.uint8))
    return str(path)


def _make_service(
    tmp_path,
    *,
    robot=None,
    detection=None,
    config=None,
    image_size=(1280, 960),
    logger=None,
    motion=None,
    waypoints=None,
):
    # 缺省臂位 = SWEEP_ANCHOR_POSE（sweep 场景语义：start 时吸盘已对准标定块顶）；
    # 缺省替身携带块物理世界（issue #1863：selfcheck 抓放舞步需要块随刚体运动；
    # 缺省锚定恰好对心 → e=0 场景，偏移场景由测试构造锚定位姿偏移 e 的 robot）
    robot = robot or CarriedBlockRobot(SWEEP_ANCHOR_POSE)
    image_path = _image_file(tmp_path, *image_size)
    store = CameraModelStore(tmp_path / "camera_model.json")
    service = HomographySweepService(
        robot=robot,
        waypoints=waypoints or FakeWaypoints(SWEEP_WAYPOINTS),
        get_context=lambda: FakeContext(FakeVision(image_path)),
        detection=detection or FakeDetection(robot),
        config=config or _config(image_dir=str(tmp_path)),
        motion=motion or FakeMotionManager(robot),
        logger=logger,
        camera_model_store=store,
    )
    return service, robot, store


async def _run_locate(service, max_rounds: int = 10) -> dict:
    """推进 locate 步到 done（逐子阶段 confirm，模拟前端自动循环）。"""
    for _ in range(max_rounds):
        result = await service.confirm_step("locate")
        if result.get("done"):
            return result
    raise AssertionError("locate 未在预期轮数内完成")


async def _run_to_review(service, grid_step_mm: float | None = 150.0) -> dict:
    """经序列接口推进到 review：start（前置 anchor）→ locate → 逐点扫完 →
    selfcheck 斜角自检舞步（issue #1863，缺省干净场景 e=0 直接过）→ review。

    返回 selfcheck confirm 的结果（含 solved_e_mm/corrected/passed 供断言复用）。
    """
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=grid_step_mm)
    await _run_locate(service)
    for _ in range(start["total_points"]):
        result = await service.confirm_step("sweep")
        if result["phase"] == "selfcheck":
            break
    selfcheck = await service.confirm_step("selfcheck")
    assert selfcheck["passed"] is True, f"干净场景自检须通过: {selfcheck}"
    assert selfcheck["phase"] == "review"
    return selfcheck


__all__ = [
    "BLOCK_HEIGHT",
    "CarriedBlockRobot",
    "FakeContext",
    "FakeDetection",
    "FakeMotionManager",
    "FakePlacementMotion",
    "FakeRobot",
    "FakeVision",
    "FakeWaypoints",
    "SLOT_CENTERS",
    "SLOT_FLOOR_TOUCH",
    "SOURCE_OBS",
    "SWEEP_ANCHOR_POSE",
    "SWEEP_BLOCK_XY",
    "SWEEP_OBS",
    "SWEEP_WAYPOINTS",
    "TABLE_TOUCH",
    "_config",
    "_image_file",
    "_make_service",
    "_run_locate",
    "_run_to_review",
    "synthesize_tip_touch_poses",
]
