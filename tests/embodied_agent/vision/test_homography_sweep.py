"""HomographySweepService 多高度会话状态机直测（issue #590；#649 收口为纯模型会话）。

直接注入 fake 依赖驱动状态机：start → anchor → sweep（多档 × 网格）→
review(exclude) → finish（求解 + 质量闸 + 直接发布模型，平面存档缺省）的相位守卫、
越界、质量门与发布链全部在此断言。槽底/台面多拍聚合标定（issue #649 模块 2）
专属测试见 test_plane_session.py。检测像素经 camera_model_testkit 的
cv2 投影 oracle 按当帧臂位姿生成（与生产解算数学自洽，不复刻公式）。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import asyncio  # noqa: E402
import math  # noqa: E402

from camera_model_testkit import (  # noqa: E402
    ANCHOR_PLANE_PHYS,
    ANCHOR_TOUCH,
    CUP_OFFSET,
    FOCAL,
    HEIGHT,
    OBS_XY,
    OBS_Z,
    WIDTH,
    consistent_detection,
    flange_pose,
    project,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402
from embodied_agent.vision.colors import ZH_TO_EN  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402

# 场景：标定观察位（托盘区）与台面观察位（源区）。观察位须在 AUBO-i5 工作半径内
# 支撑 150mm 网格 × 3 档（issue #632 anchor 可达性硬闸：testkit 缺省观察位
# (0.30,-0.25,0.60) 下档 3 角点 0.96m 越界，故测试场景把观察位挪近基座并降高）
SWEEP_OBS = RobotPose(0.20, -0.15, 0.50, *flange_pose().quaternion)
# 锚定块顶面保持在光轴落点附近
BLOCK_XY = (SWEEP_OBS.x + 0.166, SWEEP_OBS.y + 0.006)
ANCHOR_POSE = RobotPose(BLOCK_XY[0], BLOCK_XY[1], ANCHOR_PLANE_PHYS + CUP_OFFSET, *flange_pose().quaternion)
SOURCE_OBS = RobotPose(0.28, 0.30, 0.55, *flange_pose().quaternion)
# 平面真值（接触高度）：槽底 = 锚定块顶 − 30mm；台面 = 0.09
SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR_TOUCH  # = 0.03

_WAYPOINTS = {
    TARGET_AREA_OBS: SWEEP_OBS,
    SOURCE_AREA_OBS: SOURCE_OBS,
}


class FakeRobot:
    """状态驱动的机械臂 fake：move_to/goto_waypoint 改当前位姿，get_pose 读回。"""

    def __init__(self, pose: RobotPose = ANCHOR_POSE):
        self.pose = pose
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
    """点位查询 fake；缺省用模块场景点位，可达性闸测试注入自定义映射。"""

    def __init__(self, mapping: dict | None = None):
        self._mapping = _WAYPOINTS if mapping is None else mapping

    def get(self, name: str):
        return self._mapping.get(name)


class FakePlacementMotion:
    """PlacementMotion fake：只伪造 jog_translation I/O（相对平移），委托 FakeRobot。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot

    async def jog_translation(self, dx: float, dy: float, dz: float) -> bool:
        pose = self._robot.pose
        return await self._robot.move_to(RobotPose(pose.x + dx, pose.y + dy, pose.z + dz, *pose.quaternion))


class FakeMotionManager:
    """运动边界 fake：只伪造 I/O 编排，move_sweep/goto 委托 FakeRobot。"""

    def __init__(self, robot: FakeRobot):
        self._robot = robot

    async def start_homography(self):
        return self

    async def start_placement(self):
        return FakePlacementMotion(self._robot)

    async def return_to_observation(self, waypoint: str) -> bool:
        await self._robot.goto_waypoint(waypoint)
        return True

    async def move_sweep(self, pose) -> bool:
        return await self._robot.move_to(pose)


class FakeDetection:
    """检测 fake：按当帧臂位姿经投影 oracle 生成与生产数学自洽的像素。

    - 标定色（RED）：投影锚定块（固定世界位置，任意臂位姿）；
    - 槽色（非 RED）：在槽底平面铺六个 30mm 方块（固定世界位置）；
    - 掉检控制：fail_calls 集合内的调用序号返回空检。
    """

    def __init__(self, robot: FakeRobot, *, block_color: str = EN_RED, distortion=None):
        self._robot = robot
        self._block_color = ZH_TO_EN.get(block_color, block_color)
        self._distortion = distortion  # 可辨识性闸测试：None = 强畸变真值；零向量 = 无畸变观测（issue #670）
        self.fail_calls: set[int] = set()
        self.calls = 0
        slot_centers = [
            (0.42 + 0.085 * i, -0.24)
            for i in range(6)  # 85mm 间距六槽
        ]
        self._slot_squares = {
            en: (center, SLOT_FLOOR_TOUCH)
            for en, center in zip(ZH_TO_EN.values(), slot_centers)
            if en != self._block_color
        }

    def detect(self, image, color, waypoint, *, policy=None):
        index = self.calls
        self.calls += 1
        color_en = ZH_TO_EN.get(color, color)
        pose = self._robot.pose
        if index in self.fail_calls:
            return ([], "calibrated")
        if color_en == self._block_color:
            # table 阶段以台面观察位调检测：块已挪到源区台面（顶 = 台面 + 块高）
            if waypoint == SOURCE_AREA_OBS:
                det = consistent_detection(
                    BLOCK_XY, plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT, pose=pose, distortion=self._distortion
                )
            else:
                det = consistent_detection(BLOCK_XY, plane_touch_z=ANCHOR_TOUCH, pose=pose, distortion=self._distortion)
        elif color_en in self._slot_squares:
            center, plane = self._slot_squares[color_en]
            det = consistent_detection(center, plane_touch_z=plane, pose=pose, distortion=self._distortion)
        else:
            return ([], "calibrated")
        return ([det], "calibrated")


class _ScaledDetection:
    """把投影 oracle 的 1280 基准像素等比缩放到目标分辨率，可叠加逐点交替抖动。

    归一化几何不变（同 HFOV），缩放后与目标分辨率内参自洽；面积按 sx·sy
    平方律缩放（#639 面积口径下估高消费 det["area"]，不随缩放会静默失真）；
    交替 ± 抖动制造无法被主点平移吸收的残差，用于把重投影顶进闸区间（issue #644）。
    """

    def __init__(self, base, *, sx: float, sy: float, jitter_px: float = 0.0):
        self._base = base
        self._sx = sx
        self._sy = sy
        self._jitter = jitter_px
        self._i = 0

    def detect(self, image, color, waypoint, *, policy=None):
        detections, status = self._base.detect(image, color, waypoint, policy=policy)
        out = []
        for det in detections:
            sign = 1.0 if self._i % 2 == 0 else -1.0
            self._i += 1
            scaled = dict(det)
            scaled["center_u"] = det["center_u"] * self._sx + sign * self._jitter
            scaled["center_v"] = det["center_v"] * self._sy
            scaled["corners_px"] = [(u * self._sx + sign * self._jitter, v * self._sy) for u, v in det["corners_px"]]
            scaled["area"] = det["area"] * self._sx * self._sy
            out.append(scaled)
        return (out, status)


class FakeVision:
    def __init__(self, image_path: str):
        self.image_path = image_path
        self.captures = 0

    async def capture_task_card(self) -> str:
        self.captures += 1
        return self.image_path


class FakeContext:
    def __init__(self, vision):
        self.vision = vision


def _config(**overrides) -> AppConfig:
    values = {
        "vision_backend": "opencv",
        "camera_focal_px": FOCAL,
        "camera_tier_raises_m": "0.0,0.05,0.10",
        "anchor_min_drop_m": 0.05,
        "image_dir": "./data/images",
    }
    values.update(overrides)
    return AppConfig(**values)


def _image_file(tmp_path, width: int = 1280, height: int = 960) -> str:
    """真实灰度 jpeg：finish 探相机分辨率读它（默认 1280×960）。"""
    path = tmp_path / "00_sweep.jpeg"
    cv2.imwrite(str(path), np.zeros((height, width), dtype=np.uint8))
    return str(path)


def _make_service(tmp_path, *, robot=None, detection=None, config=None, image_size=(1280, 960)):
    robot = robot or FakeRobot()
    image_path = _image_file(tmp_path, *image_size)
    service = HomographySweepService(
        robot=robot,
        waypoints=FakeWaypoints(),
        get_context=lambda: FakeContext(FakeVision(image_path)),
        detection=detection or FakeDetection(robot),
        config=config or _config(image_dir=str(tmp_path)),
        motion=FakeMotionManager(robot),
        camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
    )
    return service, robot


async def _run_to_review(service) -> None:
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.anchor()
    await service.tip_skip()  # 杯尖双触（issue #658）可选相位：跳过进扫点
    for _ in range(27):
        result = await service.sweep()
        if result["phase"] == "review":
            break


@pytest.mark.asyncio
async def test_start_validations(tmp_path):
    service, _robot = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="未示教"):
        await service.start(waypoint="nope", color=EN_RED, grid_step_mm=150.0)
    bad = _make_service(tmp_path, config=_config(camera_tier_raises_m="0.05,0.10"))
    with pytest.raises(HomographySessionError, match="标准高度"):
        await bad[0].start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)


@pytest.mark.asyncio
async def test_anchor_min_drop_guard_and_success(tmp_path):
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # 臂停在观察位高度 → 拒绝（防把相机高度当块顶）
    robot.pose = flange_pose()
    with pytest.raises(HomographySessionError, match="观察位附近"):
        await service.anchor()
    # 降到块顶 → 记录 anchor，回观察位，进入杯尖双触相位（issue #658）
    robot.pose = ANCHOR_POSE
    result = await service.anchor()
    assert result["phase"] == "tip"
    assert result["anchor"]["z"] == pytest.approx(ANCHOR_TOUCH)
    assert robot.pose.z == pytest.approx(SWEEP_OBS.z)
    session = service.session_view()
    assert session["total_points"] == 27  # 3 档 × 9 点


@pytest.mark.asyncio
async def test_sweep_phase_guards(tmp_path):
    service, _robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="anchor"):
        await service.sweep()
    await service.anchor()
    with pytest.raises(HomographySessionError, match="杯尖偏心双触"):
        await service.sweep()
    await service.tip_skip()
    with pytest.raises(HomographySessionError, match="越界"):
        await service.sweep(27)


@pytest.mark.asyncio
async def test_tip_dual_touch_solves_and_publishes(tmp_path):
    """杯尖双触（issue #658）：两触位姿由已知偏心 w 合成 → 解算恢复 w 并随模型发布。"""
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.anchor()

    w_true = (0.004, 0.002)
    rz0 = SWEEP_OBS.rz
    # 物理接触点 P = anchor 法兰 + Rz(rz_anchor)·w（生产同口径构造合成真值）
    px = ANCHOR_POSE.x + math.cos(rz0) * w_true[0] - math.sin(rz0) * w_true[1]
    py = ANCHOR_POSE.y + math.sin(rz0) * w_true[0] + math.cos(rz0) * w_true[1]
    for side, sign in (("pos", 1.0), ("neg", -1.0)):
        prepare = await service.tip_prepare(side)
        assert prepare["ok"] is True
        rz_i = rz0 + sign * math.pi / 4.0
        qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, rz_i)
        robot.pose = RobotPose(
            x=px - (math.cos(rz_i) * w_true[0] - math.sin(rz_i) * w_true[1]),
            y=py - (math.sin(rz_i) * w_true[0] + math.cos(rz_i) * w_true[1]),
            z=ANCHOR_TOUCH,
            qw=qw,
            qx=qx,
            qy=qy,
            qz=qz,
        )
        result = await service.tip_confirm(side)
    assert result["tip_eccentricity_xy"] == pytest.approx([4.0, 2.0], abs=1e-6)

    skip = await service.tip_skip()
    assert skip["phase"] == "sweep"
    for _ in range(27):
        swept = await service.sweep()
        if swept["phase"] == "review":
            break
    finish = await service.finish()
    assert finish["published"] is True
    stored = service._store.load()
    assert stored.cup_eccentricity_xy == pytest.approx(w_true, abs=1e-9)


@pytest.mark.asyncio
async def test_tip_confirm_z_window_guard(tmp_path):
    """双触确认 z 窗口：未降到块顶接触高度即确认 → 显式报错。"""
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.anchor()
    await service.tip_prepare("pos")
    # 臂停在就位高度（anchor 上方 50mm），未点动下降
    with pytest.raises(HomographySessionError, match="未触到标定块顶面"):
        await service.tip_confirm("pos")


@pytest.mark.asyncio
async def test_tip_solve_guard_rejects_and_clears(tmp_path):
    """双触守卫拒收（两触 z 不一致 = 未触同一点）：报错并清空触摸记录，可重触。"""
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.anchor()
    for side, sign, z in (("pos", 1.0, ANCHOR_TOUCH), ("neg", -1.0, ANCHOR_TOUCH - 0.005)):
        rz_i = SWEEP_OBS.rz + sign * math.pi / 4.0
        qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, rz_i)
        robot.pose = RobotPose(x=ANCHOR_POSE.x, y=ANCHOR_POSE.y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)
        if side == "pos":
            await service.tip_confirm(side)
        else:
            with pytest.raises(HomographySessionError, match="解算拒收"):
                await service.tip_confirm(side)
    assert service.session_view()["tip_touches"] == []  # 已清空待重触


@pytest.mark.asyncio
async def test_tip_skip_without_measurement_publishes_none(tmp_path):
    """跳过双触：模型发布杯尖偏心为 None（抓取回退置零）。"""
    service, _robot = _make_service(tmp_path)
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["published"] is True
    stored = service._store.load()
    assert stored.cup_eccentricity_xy is None


@pytest.mark.asyncio
async def test_full_session_publishes_model_without_archives(tmp_path):
    """happy path（issue #649 模块 1）：多档扫点 → finish（求解 + 质量闸）→ 直接发布模型，
    平面存档缺省（None），槽底/台面由独立平面标定模块负责。"""
    service, robot = _make_service(tmp_path)
    await _run_to_review(service)
    assert service.session_view()["phase"] == "review"

    # 复核：剔除一个点并重扫（覆盖 exclude 分支）
    service.exclude(4)
    resweep = await service.sweep(4)
    assert resweep["status"] == "confirmed"

    finish = await service.finish()
    assert finish["published"] is True
    assert finish["reprojection_error_px"] < 0.05  # 合成干净数据：几何精确恢复
    assert service.session_view() == {"active": False}
    # store 已落模型，平面存档缺省（模块 2 未标定）
    stored = service._store.load()
    assert stored is not None
    assert stored.plane_archives is None
    assert stored.model.quality.tier_count == 3
    assert stored.model.anchor_touch_z == pytest.approx(ANCHOR_TOUCH)


@pytest.mark.asyncio
async def test_quality_gate_scales_with_image_width(tmp_path):
    """质量闸阈值按图宽换算（issue #644）且基准大幅放宽（#639 复审：10.0px@1280
    名义保留只拦灾难性数据）：同一 ±12px 交替抖动数据，等比 2× 宽度（2560，
    闸 20.0px）finish 通过且误差落在（10.0, 20.0]；基准 1280（闸 10.0px）被拦。
    用 4:3 等比分辨率验证换算机制——3:2 非等比缩放破坏方形象素假设，不在此测。"""

    def build(width, height, focal):
        robot = FakeRobot()
        detection = _ScaledDetection(FakeDetection(robot), sx=width / WIDTH, sy=height / HEIGHT, jitter_px=12.0)
        service, _ = _make_service(
            tmp_path,
            robot=robot,
            detection=detection,
            config=_config(image_dir=str(tmp_path), camera_focal_px=focal),
            image_size=(width, height),
        )
        return service

    service = build(2560, 1920, FOCAL * 2.0)
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["published"] is True
    assert 10.0 < finish["reprojection_error_px"] <= 20.0  # 抖动未被主点吸收、未超换算闸

    service = build(1280, 960, FOCAL)
    await _run_to_review(service)
    with pytest.raises(HomographySessionError, match="超阈值（10.0px）"):
        await service.finish()


@pytest.mark.asyncio
async def test_quality_gate_relaxed_admits_normal_data(tmp_path):
    """#639 复审裁决：闸放宽到名义保留——±1.5px 抖动的合格数据（重投影落在
    (1.0, 10.0]，旧 1.0px 闸必拦）在新阈值下 finish 通过；指标仍照常计算与返回。"""

    def build(width, height, focal):
        robot = FakeRobot()
        detection = _ScaledDetection(FakeDetection(robot), sx=width / WIDTH, sy=height / HEIGHT, jitter_px=1.5)
        service, _ = _make_service(
            tmp_path,
            robot=robot,
            detection=detection,
            config=_config(image_dir=str(tmp_path), camera_focal_px=focal),
            image_size=(width, height),
        )
        return service

    service = build(1280, 960, FOCAL)
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["published"] is True
    # 误差超过旧 1.0px 闸（旧口径必拦）但在新 10.0px 闸内放行；指标保留可读
    assert 1.0 < finish["reprojection_error_px"] <= 10.0


@pytest.mark.asyncio
async def test_finish_tier_point_insufficiency(tmp_path):
    """某档确认点不足（<6）→ finish 显式报错，不产模型。"""
    service, _robot = _make_service(tmp_path)
    await _run_to_review(service)
    # 掏空第 2 档（点 9..17）中的 5 个 → 剩 4 个 < 6
    for index in range(9, 14):
        service.exclude(index)
    with pytest.raises(HomographySessionError, match="确认点不足"):
        await service.finish()


@pytest.mark.asyncio
async def test_phase_guard_for_finish(tmp_path):
    service, _robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="不允许 finish"):
        await service.finish()


@pytest.mark.asyncio
async def test_cancel_discards_session(tmp_path):
    service, _robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.anchor()
    await service.tip_skip()
    await service.sweep()
    result = await service.cancel()
    assert result == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
    assert service._store.load() is None  # 未发布任何模型


@pytest.mark.asyncio
async def test_sweep_tier_pose_uses_scaled_step(tmp_path):
    """抬高档步距按距离比例放大、z 抬到档位高度（#590 spec）。"""
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.anchor()
    await service.tip_skip()
    await service.sweep(4)  # 第 1 档中心点（档内序号 4）
    await service.sweep(13)  # 第 2 档中心点（9 + 4）
    tier1_move = robot.moves[-2]
    tier2_move = robot.moves[-1]
    assert tier1_move.z == pytest.approx(SWEEP_OBS.z)
    assert tier2_move.z == pytest.approx(SWEEP_OBS.z + 0.05)
    # 第 2 档步距放大比例 = 距离比
    dist_ratio = (SWEEP_OBS.z + 0.05 - ANCHOR_TOUCH) / (SWEEP_OBS.z - ANCHOR_TOUCH)
    assert tier2_move.x == pytest.approx(tier1_move.x, abs=1e-6)  # 中心点偏移为 0
    await service.sweep(14)  # 第 2 档 (+step, 0) 网格点（9 + 5）
    offset_move = robot.moves[-1]
    assert offset_move.x == pytest.approx(SWEEP_OBS.x + 0.15 * dist_ratio, abs=1e-6)


@pytest.mark.asyncio
async def test_concurrent_start_conflict(tmp_path):
    service, _robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="进行中"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    forced = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, force=True)
    assert forced["ok"] is True


@pytest.mark.asyncio
async def test_anchor_reachability_gate_blocks_and_recovers(tmp_path):
    """anchor 可达性硬闸（issue #632 现场几何）：越界 → 报错停在 anchor、臂不动；
    重示教更近的观察位后直接重新 anchor 即恢复（会话不废）。"""
    from dataclasses import replace

    obs = RobotPose(-0.589219, -0.278241, 0.440336, *flange_pose().quaternion)  # 现场 target_area_obs
    anchor_pose = RobotPose(-0.5725, -0.2978, 0.0943, *flange_pose().quaternion)  # 现场块顶接触高度
    robot = FakeRobot(anchor_pose)
    waypoints = FakeWaypoints({TARGET_AREA_OBS: obs, SOURCE_AREA_OBS: SOURCE_OBS})
    service = HomographySweepService(
        robot=robot,
        waypoints=waypoints,
        get_context=lambda: FakeContext(FakeVision(_image_file(tmp_path))),
        detection=FakeDetection(robot),
        config=_config(image_dir=str(tmp_path)),
        motion=FakeMotionManager(robot),
        camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=40.0)

    with pytest.raises(HomographySessionError) as exc_info:
        await service.anchor()
    message = str(exc_info.value)
    assert "扫点可达性预检未通过" in message
    assert "档3 点1" in message  # 现场连续 42 次 IK_FAIL 的最远角
    assert "最大可用值约" in message
    # 不过闸：phase 停在 anchor、臂留在块顶（未回观察位、无任何运动）
    assert service.session_view()["phase"] == "anchor"
    assert robot.pose == anchor_pose
    assert robot.moves == []

    # 恢复路径：观察位往基座方向重示教 5cm，无需取消会话直接重新 anchor
    waypoints._mapping[TARGET_AREA_OBS] = replace(obs, x=obs.x + 0.05)
    result = await service.anchor()
    assert result["phase"] == "tip"


@pytest.mark.asyncio
async def test_session_jog_allowed_in_anchor_and_tip(tmp_path):
    """会话内 jog（issue #668）：anchor/tip 相位放行，运动走 PlacementMotion.jog_translation，
    z 向下降即满足触摸就位；返回当前位姿供前端回显。"""
    service, robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # anchor 相位：z 向点动下降（细步防撞）
    z0 = robot.pose.z
    res = await service.jog(axis="z", direction=-1, translation_step_mm=2.0)
    assert robot.pose.z == pytest.approx(z0 - 0.002)
    assert res["phase"] == "anchor"
    assert res["pose"]["z"] == pytest.approx(z0 - 0.002)
    # x 平移与 + 方向
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=5.0)
    assert robot.pose.x == pytest.approx(x0 + 0.005)

    await service.anchor()
    # tip 相位：就位后 z 向点动下降接触块顶
    z1 = robot.pose.z
    await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    assert robot.pose.z == pytest.approx(z1 - 0.001)


@pytest.mark.asyncio
async def test_session_jog_rejected_in_sweep_and_review(tmp_path):
    """会话内 jog（issue #668）：sweep/review 相位拒绝——网格点位由基准位姿推算，
    手动移位破坏点对恒等式（明确提示「扫点期间禁止点动」）。"""
    # review 相位拒绝
    service, _robot = _make_service(tmp_path)
    await _run_to_review(service)
    assert service.session_view()["phase"] == "review"
    with pytest.raises(HomographySessionError, match="扫点期间禁止点动"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    # sweep 相位拒绝
    service2, _robot2 = _make_service(tmp_path)
    await service2.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service2.anchor()
    await service2.tip_skip()
    await service2.sweep()
    assert service2.session_view()["phase"] == "sweep"
    with pytest.raises(HomographySessionError, match="扫点期间禁止点动"):
        await service2.jog(axis="x", direction=1, translation_step_mm=1.0)


@pytest.mark.asyncio
async def test_session_jog_no_session_and_validation(tmp_path):
    """会话内 jog（issue #668）：无会话拒绝；axis/direction/步长表参数校验。"""
    service, _robot = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="axis 必须为 x/y/z"):
        await service.jog(axis="roll", direction=1, translation_step_mm=1.0)
    with pytest.raises(HomographySessionError, match="direction"):
        await service.jog(axis="x", direction=2, translation_step_mm=1.0)
    with pytest.raises(HomographySessionError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=0.3)


@pytest.mark.asyncio
async def test_session_jog_motion_released_on_cancel(tmp_path):
    """会话内 jog（issue #668）：start 建立 `_jog_motion`，cancel 释放（照 plane 抄）。"""
    service, _robot = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    assert service._jog_motion is not None
    await service.cancel()
    assert service._jog_motion is None


# 静态引用守卫：project/oracle 未被误删（testkit 复用同一投影）
def _static_oracle_guard():
    pixels = project(np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]]), (OBS_XY[0], OBS_XY[1], OBS_Z))
    assert pixels.shape == (1, 2)


# ─── 可辨识性闸（issue #670 期 1，改善量判据）───

# 判据（主代理裁决后定稿）：解畸变相对零畸变的重投影改善
# improvement = reproj_zero − reproj_distorted ≤ 噪声 reproj_distorted × MARGIN → 不可辨识，
# 发布零畸变模型 + distortion_gated=True。现场 27 点重放：0.7315→0.6384 改善 0.09px < 噪声 0.64px → gated。
# 干净零畸变合成数据（拟合微畸变即噪声拟合，改善≈0）→ gated=True 收缩正确；
# 强畸变合成数据（零畸变残差 ≫ 解畸变残差，改善大）→ gated=False 保留。


@pytest.mark.asyncio
async def test_distortion_gate_shrinks_zero_for_undistorted_data(tmp_path):
    """闸触发分支：零畸变合成扫点数据 → 畸变拟合改善≈0 ≤ 噪声 → 收缩为零畸变
    发布 + warnings + distortion_gated=True（不把噪声拟合当畸变入库）。"""
    robot = FakeRobot()
    service, _ = _make_service(
        tmp_path,
        robot=robot,
        detection=FakeDetection(robot, distortion=np.zeros(4)),
    )
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["published"] is True
    assert finish["distortion_gated"] is True
    assert finish["distortion"] == [0.0, 0.0, 0.0, 0.0]
    assert any("不可辨识" in w for w in finish["warnings"])
    stored = service._store.load()
    assert stored is not None
    assert stored.model.distortion == (0.0, 0.0, 0.0, 0.0)


@pytest.mark.asyncio
async def test_distortion_gate_keeps_strong_distortion(tmp_path):
    """闸保留分支：强畸变合成数据（testkit 真值，零畸变残差 ≫ 解畸变残差，
    改善大 > 噪声）→ 保留畸变 + gated=False。"""
    service, _ = _make_service(tmp_path)  # 缺省 FakeDetection = 强畸变真值
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["distortion_gated"] is False
    assert finish["distortion"] != [0.0, 0.0, 0.0, 0.0]
    assert not any("不可辨识" in w for w in finish["warnings"])


@pytest.mark.asyncio
async def test_distortion_solve_disabled_config_publishes_zero(tmp_path):
    """camera_distortion_solve=False（主动关闭）：直接零畸变求解 + gated=False
    （区分主动关闭与被动收缩），warnings 记配置关闭。

    用零畸变合成数据（零畸变求解能过质量闸）；强畸变数据 + 关闭求解会因残差
    超闸而阻断（14.9px > 10px），是配置与数据矛盾的诚实结果，且阻断消息附
    「请开启 camera_distortion_solve」提示（另测不覆盖）。
    """
    robot = FakeRobot()
    service, _ = _make_service(
        tmp_path,
        robot=robot,
        detection=FakeDetection(robot, distortion=np.zeros(4)),
        config=_config(image_dir=str(tmp_path), camera_distortion_solve=False),
    )
    await _run_to_review(service)
    finish = await service.finish()
    assert finish["distortion_gated"] is False
    assert finish["distortion"] == [0.0, 0.0, 0.0, 0.0]
    assert any("已配置关闭" in w for w in finish["warnings"])


asyncio.get_event_loop() if False else None  # 保持 asyncio 引用（静态检查用途）
