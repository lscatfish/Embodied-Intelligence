"""HomographySweepService 多高度会话序列引擎直测（issue #590；#672 期 3 序列化）。

直接注入 fake 依赖经序列公开接口驱动：start → confirm(anchor) → skip/confirm(tip
杯尖双触) → confirm(sweep)（多档 × 网格逐点）→ confirm(review)（exclude/重扫/finish
求解 + 质量闸 + 直接发布模型，平面存档缺省）的游标守卫、越界、质量门与发布链全部
在此断言（断言只走公开接口）。槽底/台面多拍聚合标定（issue #649 模块 2）专属测试
见 test_plane_session.py。检测像素经 camera_model_testkit 的 cv2 投影 oracle 按当帧
臂位姿生成（与生产解算数学自洽，不复刻公式）。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import asyncio  # noqa: E402
import math  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/vision 目录入 sys.path（camera_model_testkit / color_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SOURCE_OBS,
    SWEEP_ANCHOR_POSE,
    SWEEP_BLOCK_XY,
    SWEEP_OBS,
    SWEEP_WAYPOINTS,
    FakeContext,
    FakeMotionManager,
    FakeRobot,
    FakeVision,
    FakeWaypoints,
)
from camera_model_testkit import (  # noqa: E402
    ANCHOR_PLANE_PHYS,
    ANCHOR_TOUCH,
    FOCAL,
    HEIGHT,
    OBS_XY,
    OBS_Z,
    WIDTH,
    consistent_detection,
    flange_pose,
    project,
    synthetic_model,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.homography.sweep import HomographySessionError, HomographySweepService  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.colors import ZH_TO_EN  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

# 场景几何随 testkit 单一定义（#672 期 3 收敛）；保留短名供断言引用
BLOCK_XY = SWEEP_BLOCK_XY
ANCHOR_POSE = SWEEP_ANCHOR_POSE
# 平面真值（接触高度）：槽底 = 锚定块顶 − 30mm；台面 = 0.09
SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR_TOUCH  # = 0.03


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


class _CenterProjectionDetection:
    """中心点直接投影口径的检测 fake（issue #670 期 2 归中场景配套）。

    consistent_detection 的中心 = 四角投影均值（生产 minAreaRect 同族口径），
    与中心点真投影在远离主点处有 ~0.1~3px 系统差——归中场景网格围绕块、块随
    扫点跨越主点到远端，该口径差随分辨率等比放大。质量闸换算测试要的是
    「jitter 误差主导」，用中心投影口径排除这一干扰（project 是 testkit
    独立 oracle，非生产数学复刻）。
    """

    def __init__(self, robot: FakeRobot):
        self._robot = robot

    def detect(self, image, color, waypoint, *, policy=None):
        pose = self._robot.pose
        world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
        u, v = project(world, (pose.x, pose.y, pose.z))[0]
        return (
            [
                {
                    "center_u": float(u),
                    "center_v": float(v),
                    "corners_px": [
                        (float(u - 15), float(v - 15)),
                        (float(u + 15), float(v - 15)),
                        (float(u + 15), float(v + 15)),
                        (float(u - 15), float(v + 15)),
                    ],
                    "angle_deg": 0.0,
                    "area": 900.0,
                }
            ],
            "calibrated",
        )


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


class FakeLogger:
    """日志 fake：收集 (action, message) 供归中/覆盖警告断言。"""

    def __init__(self):
        self.entries: list[tuple[str, str]] = []

    def log(self, scope: str, action: str, message: str) -> None:
        self.entries.append((action, message))


def _make_service(tmp_path, *, robot=None, detection=None, config=None, image_size=(1280, 960), logger=None):
    # 缺省臂位 = ANCHOR_POSE（sweep 场景语义：start 时吸盘已对准标定块顶）
    robot = robot or FakeRobot(ANCHOR_POSE)
    image_path = _image_file(tmp_path, *image_size)
    store = CameraModelStore(tmp_path / "camera_model.json")
    service = HomographySweepService(
        robot=robot,
        waypoints=FakeWaypoints(SWEEP_WAYPOINTS),
        get_context=lambda: FakeContext(FakeVision(image_path)),
        detection=detection or FakeDetection(robot),
        config=config or _config(image_dir=str(tmp_path)),
        motion=FakeMotionManager(robot),
        logger=logger,
        camera_model_store=store,
    )
    return service, robot, store


async def _run_to_review(service, grid_step_mm: float = 150.0) -> None:
    """经序列接口推进到 review：start → confirm(anchor) → skip(tip) → 逐点扫完。"""
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=grid_step_mm)
    await service.confirm_step("anchor")
    await service.skip_step("tip")
    for _ in range(start["total_points"]):
        result = await service.confirm_step("sweep")
        if result["phase"] == "review":
            break


@pytest.mark.asyncio
async def test_start_validations(tmp_path):
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="未示教"):
        await service.start(waypoint="nope", color=EN_RED, grid_step_mm=150.0)
    bad_service, _, _ = _make_service(tmp_path, config=_config(camera_tier_raises_m="0.05,0.10"))
    with pytest.raises(HomographySessionError, match="标准高度"):
        await bad_service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)


@pytest.mark.asyncio
async def test_anchor_min_drop_guard_and_success(tmp_path):
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # 臂停在观察位高度 → 拒绝（防把相机高度当块顶）
    robot.pose = flange_pose()
    with pytest.raises(HomographySessionError, match="观察位附近"):
        await service.confirm_step("anchor")
    # 降到块顶 → 记录 anchor，回观察位，进入杯尖双触相位（issue #658）
    robot.pose = ANCHOR_POSE
    result = await service.confirm_step("anchor")
    assert result["phase"] == "tip"
    assert result["anchor"]["z"] == pytest.approx(ANCHOR_TOUCH)
    assert robot.pose.z == pytest.approx(SWEEP_OBS.z)
    # anchor 确认后扫点基准自动归中（issue #670 期 2）：无模型 fallback 下
    # sweep_base.xy = 块世界 xy（光轴对块），z 与姿态保持观察位族
    session = service.session_view()
    assert session["sweep_base_pose"]["x"] == pytest.approx(BLOCK_XY[0])
    assert session["sweep_base_pose"]["y"] == pytest.approx(BLOCK_XY[1])
    assert session["sweep_base_pose"]["z"] == pytest.approx(SWEEP_OBS.z)
    assert robot.pose.x == pytest.approx(BLOCK_XY[0])  # 臂已回归中观察位
    assert session["total_points"] == 27  # 3 档 × 9 点


@pytest.mark.asyncio
async def test_sequence_cursor_guards(tmp_path):
    """游标守卫（issue #672 期 3）：只有当前步骤可驱动——未确认 anchor 时 sweep
    拒绝、anchor 后未过 tip 时 sweep 拒绝；确认越界点序号报错。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="当前步骤为 anchor"):
        await service.confirm_step("sweep")
    await service.confirm_step("anchor")
    with pytest.raises(HomographySessionError, match="当前步骤为 tip"):
        await service.confirm_step("sweep")
    await service.skip_step("tip")
    with pytest.raises(HomographySessionError, match="越界"):
        await service.confirm_step("sweep", {"index": 27})


@pytest.mark.asyncio
async def test_tip_dual_touch_solves_and_publishes(tmp_path):
    """杯尖双触（issue #658）：两触位姿由已知偏心 w 合成 → 解算恢复 w 并随模型发布；
    双触齐第二次 confirm 自动推进到扫点（done=True，无需再 skip）。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.confirm_step("anchor")

    w_true = (0.004, 0.002)
    rz0 = SWEEP_OBS.rz
    # 物理接触点 P = anchor 法兰 + Rz(rz_anchor)·w（生产同口径构造合成真值）
    px = ANCHOR_POSE.x + math.cos(rz0) * w_true[0] - math.sin(rz0) * w_true[1]
    py = ANCHOR_POSE.y + math.sin(rz0) * w_true[0] + math.cos(rz0) * w_true[1]
    for side, sign in (("pos", 1.0), ("neg", -1.0)):
        prepare = await service.prepare_step("tip", {"side": side})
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
        result = await service.confirm_step("tip", {"side": side})
    assert result["tip_eccentricity_xy"] == pytest.approx([4.0, 2.0], abs=1e-6)
    assert result["done"] is True  # 双触齐自动推进
    assert result["phase"] == "sweep"

    for _ in range(27):
        swept = await service.confirm_step("sweep")
        if swept["phase"] == "review":
            break
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    stored = _store.load()
    assert stored.cup_eccentricity_xy == pytest.approx(w_true, abs=1e-9)


@pytest.mark.asyncio
async def test_tip_confirm_z_window_guard(tmp_path):
    """双触确认 z 窗口：未降到块顶接触高度即确认 → 显式报错。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.confirm_step("anchor")
    await service.prepare_step("tip", {"side": "pos"})
    # 臂停在就位高度（anchor 上方 50mm），未点动下降
    with pytest.raises(HomographySessionError, match="未触到标定块顶面"):
        await service.confirm_step("tip", {"side": "pos"})


@pytest.mark.asyncio
async def test_tip_solve_guard_rejects_and_clears(tmp_path):
    """双触守卫拒收（两触 z 不一致 = 未触同一点）：报错并清空触摸记录，可重触。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.confirm_step("anchor")
    for side, sign, z in (("pos", 1.0, ANCHOR_TOUCH), ("neg", -1.0, ANCHOR_TOUCH - 0.005)):
        rz_i = SWEEP_OBS.rz + sign * math.pi / 4.0
        qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, rz_i)
        robot.pose = RobotPose(x=ANCHOR_POSE.x, y=ANCHOR_POSE.y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)
        if side == "pos":
            await service.confirm_step("tip", {"side": side})
        else:
            with pytest.raises(HomographySessionError, match="解算拒收"):
                await service.confirm_step("tip", {"side": side})
    assert service.session_view()["tip_touches"] == []  # 已清空待重触


@pytest.mark.asyncio
async def test_tip_skip_without_measurement_publishes_none(tmp_path):
    """跳过双触：模型发布杯尖偏心为 None（抓取回退置零）。"""
    service, _robot, _store = _make_service(tmp_path)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    stored = _store.load()
    assert stored.cup_eccentricity_xy is None


@pytest.mark.asyncio
async def test_full_session_publishes_model_without_archives(tmp_path):
    """happy path（issue #649 模块 1）：多档扫点 → review confirm（求解 + 质量闸）→
    直接发布模型，平面存档缺省（None），槽底/台面由独立平面标定模块负责。"""
    service, _robot, _store = _make_service(tmp_path)
    await _run_to_review(service)
    assert service.session_view()["phase"] == "review"

    # 复核：剔除一个点并重扫（exclude 旁路端点 + review confirm 带 index 重扫）
    service.exclude(4)
    resweep = await service.confirm_step("review", {"index": 4})
    assert resweep["status"] == "confirmed"

    finish = await service.confirm_step("review")
    assert finish["published"] is True
    # 亚像素恢复：检测中心口径（四角投影均值，与中心真投影有 ~0.1px 级系统差，
    # 归中场景块跨主点扫点）主导残差下界，远低于质量闸
    assert finish["reprojection_error_px"] < 0.5
    assert service.session_view() == {"active": False}
    # store 已落模型，平面存档缺省（模块 2 未标定）
    stored = _store.load()
    assert stored is not None
    assert stored.plane_archives is None
    assert stored.model.quality.tier_count == 3
    assert stored.model.anchor_touch_z == pytest.approx(ANCHOR_TOUCH)


@pytest.mark.asyncio
async def test_sequence_minus_tip_step_runs_unchanged(tmp_path, monkeypatch):
    """「删除归中」式抽检（规范 §8 锚点 2，issue #672 期 3）：CupTipDualTouchStep
    从序列删除后其余步骤零改动照常执行——anchor 确认直接进扫点（游标连跳），
    发布模型杯尖偏心 None（缺省回退），序列视图只剩三步。"""
    from embodied_agent.calibration.homography import sweep as hs

    monkeypatch.setattr(hs, "HOMOGRAPHY_SEQUENCE", (hs.AnchorTouchStep, hs.SweepStep, hs.ReviewFinishStep))
    service, _robot, store = _make_service(tmp_path)
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    assert [s["id"] for s in service.session_view()["sequence"]] == ["anchor", "sweep", "review"]
    result = await service.confirm_step("anchor")
    assert result["phase"] == "sweep"  # tip 已删除：anchor 完成即扫点
    for _ in range(start["total_points"]):
        swept = await service.confirm_step("sweep")
        if swept["phase"] == "review":
            break
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert store.load().cup_eccentricity_xy is None


@pytest.mark.asyncio
async def test_quality_gate_scales_with_image_width(tmp_path):
    """质量闸阈值按图宽换算（issue #644）且基准大幅放宽（#639 复审：10.0px@1280
    名义保留只拦灾难性数据）：同一 ±8px 交替抖动数据，等比 2× 宽度（2560，
    闸 20.0px）finish 通过且误差落在（10.0, 20.0]；基准 1280（闸 10.0px）被拦。
    用 4:3 等比分辨率验证换算机制——3:2 非等比缩放破坏方形象素假设，不在此测。

    抖动取 ±8px（issue #670 期 2 归中场景校准）：归中后网格围绕块、块跨主点
    扫点，畸变效应约 16px——抖动更大时（±12px）改善量低于噪声，期 1 可辨识性
    闸会正确收缩为零畸变导致超闸，不再是闸换算语义；±8px 下改善（≈15px）高于
    噪声（≈10px），解畸变模型直达质量闸。"""

    def build(width, height, focal):
        robot = FakeRobot(ANCHOR_POSE)
        # 中心投影口径（_CenterProjectionDetection）：排除四角均值口径差随分辨率
        # 放大的干扰，让 ±8px 抖动主导误差区间（闸换算语义，issue #644/#670 期 2）
        detection = _ScaledDetection(
            _CenterProjectionDetection(robot), sx=width / WIDTH, sy=height / HEIGHT, jitter_px=8.0
        )
        service, _, _ = _make_service(
            tmp_path,
            robot=robot,
            detection=detection,
            config=_config(image_dir=str(tmp_path), camera_focal_px=focal),
            image_size=(width, height),
        )
        return service

    service = build(2560, 1920, FOCAL * 2.0)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert 10.0 < finish["reprojection_error_px"] <= 20.0  # 抖动未被主点吸收、未超换算闸

    service = build(1280, 960, FOCAL)
    await _run_to_review(service)
    with pytest.raises(HomographySessionError, match="超阈值（10.0px）"):
        await service.confirm_step("review")


@pytest.mark.asyncio
async def test_quality_gate_relaxed_admits_normal_data(tmp_path):
    """#639 复审裁决：闸放宽到名义保留——±1.5px 抖动的合格数据（重投影落在
    (1.0, 10.0]，旧 1.0px 闸必拦）在新阈值下 finish 通过；指标仍照常计算与返回。"""

    def build(width, height, focal):
        robot = FakeRobot(ANCHOR_POSE)
        detection = _ScaledDetection(FakeDetection(robot), sx=width / WIDTH, sy=height / HEIGHT, jitter_px=1.5)
        service, _, _ = _make_service(
            tmp_path,
            robot=robot,
            detection=detection,
            config=_config(image_dir=str(tmp_path), camera_focal_px=focal),
            image_size=(width, height),
        )
        return service

    service = build(1280, 960, FOCAL)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    # 误差超过旧 1.0px 闸（旧口径必拦）但在新 10.0px 闸内放行；指标保留可读
    assert 1.0 < finish["reprojection_error_px"] <= 10.0


@pytest.mark.asyncio
async def test_finish_tier_point_insufficiency(tmp_path):
    """某档确认点不足（<6）→ finish 显式报错，不产模型。"""
    service, _robot, _store = _make_service(tmp_path)
    await _run_to_review(service)
    # 掏空第 2 档（点 9..17）中的 5 个 → 剩 4 个 < 6
    for index in range(9, 14):
        service.exclude(index)
    with pytest.raises(HomographySessionError, match="确认点不足"):
        await service.confirm_step("review")


@pytest.mark.asyncio
async def test_review_confirm_guard_before_review(tmp_path):
    """review 步骤在 anchor 阶段不可驱动（游标守卫替代旧 phase 守卫）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="当前步骤为 anchor"):
        await service.confirm_step("review")


@pytest.mark.asyncio
async def test_required_step_skip_rejected(tmp_path):
    """必需步骤（anchor）不可跳（引擎必需/可选声明，规范 §2.2 硬条款 2）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="不可跳过"):
        await service.skip_step("anchor")
    assert service.session_view()["phase"] == "anchor"  # 游标未动


@pytest.mark.asyncio
async def test_cancel_discards_session(tmp_path):
    service, _robot, store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.confirm_step("anchor")
    await service.skip_step("tip")
    await service.confirm_step("sweep")
    result = await service.cancel()
    assert result == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
    assert store.load() is None  # 未发布任何模型


@pytest.mark.asyncio
async def test_sweep_tier_pose_uses_scaled_step(tmp_path):
    """抬高档步距按距离比例放大、z 抬到档位高度（#590 spec）。

    issue #670 期 2：网格以归中观察位（sweep_base = 块世界 xy）为中心铺开。
    """
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.confirm_step("anchor")
    await service.skip_step("tip")
    await service.confirm_step("sweep", {"index": 4})  # 第 1 档中心点（档内序号 4）
    await service.confirm_step("sweep", {"index": 13})  # 第 2 档中心点（9 + 4）
    tier1_move = robot.moves[-2]
    tier2_move = robot.moves[-1]
    assert tier1_move.z == pytest.approx(SWEEP_OBS.z)
    assert tier2_move.z == pytest.approx(SWEEP_OBS.z + 0.05)
    # 中心点 = 归中观察位（无模型 fallback 下即块世界 xy）
    assert tier1_move.x == pytest.approx(BLOCK_XY[0])
    assert tier1_move.y == pytest.approx(BLOCK_XY[1])
    # 第 2 档步距放大比例 = 距离比
    dist_ratio = (SWEEP_OBS.z + 0.05 - ANCHOR_TOUCH) / (SWEEP_OBS.z - ANCHOR_TOUCH)
    assert tier2_move.x == pytest.approx(tier1_move.x, abs=1e-6)  # 中心点偏移为 0
    await service.confirm_step("sweep", {"index": 14})  # 第 2 档 (+step, 0) 网格点（9 + 5）
    offset_move = robot.moves[-1]
    assert offset_move.x == pytest.approx(BLOCK_XY[0] + 0.15 * dist_ratio, abs=1e-6)


@pytest.mark.asyncio
async def test_concurrent_start_conflict(tmp_path):
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="进行中"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    forced = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, force=True)
    assert forced["ok"] is True


@pytest.mark.asyncio
async def test_anchor_reachability_gate_blocks_and_recovers(tmp_path):
    """anchor 可达性硬闸（issue #632 现场几何）：越界 → 报错停在 anchor、臂不动；
    把标定块往基座方向挪动后重贴 anchor 直接恢复（会话不废，issue #670 期 2 归中
    后扫点基准 = 块附近，挪块即挪扫点中心）。"""
    from dataclasses import replace

    obs = RobotPose(-0.589219, -0.278241, 0.440336, *flange_pose().quaternion)  # 现场 target_area_obs
    anchor_pose = RobotPose(-0.6225, -0.2978, 0.0943, *flange_pose().quaternion)  # 现场块位再外推 5cm（越界侧）
    robot = FakeRobot(anchor_pose)
    waypoints = FakeWaypoints({TARGET_AREA_OBS: obs, SOURCE_AREA_OBS: SOURCE_OBS})
    store = CameraModelStore(tmp_path / "camera_model.json")
    service = HomographySweepService(
        robot=robot,
        waypoints=waypoints,
        get_context=lambda: FakeContext(FakeVision(_image_file(tmp_path))),
        detection=FakeDetection(robot),
        config=_config(image_dir=str(tmp_path)),
        motion=FakeMotionManager(robot),
        camera_model_store=store,
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=40.0)

    with pytest.raises(HomographySessionError) as exc_info:
        await service.confirm_step("anchor")
    message = str(exc_info.value)
    assert "扫点可达性预检未通过" in message
    assert "最大可用值约" in message
    # 不过闸：游标停在 anchor、臂留在块顶（未回归中位、无任何运动）
    assert service.session_view()["phase"] == "anchor"
    assert robot.pose == anchor_pose
    assert robot.moves == []

    # 恢复路径：把标定块往基座方向挪 10cm 重贴 anchor（无模型 fallback 下
    # sweep_base = 块世界 xy，挪块即把扫点中心拉近基座），无需取消会话
    moved_block = replace(anchor_pose, x=anchor_pose.x + 0.10)
    robot.pose = moved_block
    result = await service.confirm_step("anchor")
    assert result["phase"] == "tip"
    assert service.session_view()["sweep_base_pose"]["x"] == pytest.approx(moved_block.x)


@pytest.mark.asyncio
async def test_session_jog_allowed_in_anchor_and_tip(tmp_path):
    """会话内 jog（issue #668）：anchor/tip 步骤放行，运动走 PlacementMotion.jog_translation，
    z 向下降即满足触摸就位；返回当前位姿供前端回显。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # anchor 步骤：z 向点动下降（细步防撞）
    z0 = robot.pose.z
    res = await service.jog(axis="z", direction=-1, translation_step_mm=2.0)
    assert robot.pose.z == pytest.approx(z0 - 0.002)
    assert res["phase"] == "anchor"
    assert res["pose"]["z"] == pytest.approx(z0 - 0.002)
    # x 平移与 + 方向
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=5.0)
    assert robot.pose.x == pytest.approx(x0 + 0.005)

    await service.confirm_step("anchor")
    # tip 步骤：就位后 z 向点动下降接触块顶
    z1 = robot.pose.z
    await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    assert robot.pose.z == pytest.approx(z1 - 0.001)


@pytest.mark.asyncio
async def test_session_jog_rejected_in_sweep_and_review(tmp_path):
    """会话内 jog（issue #668）：sweep/review 步骤拒绝——网格点位由基准位姿推算，
    手动移位破坏点对恒等式（明确提示「扫点期间禁止点动」）。"""
    # review 步骤拒绝
    service, _robot, _store = _make_service(tmp_path)
    await _run_to_review(service)
    assert service.session_view()["phase"] == "review"
    with pytest.raises(HomographySessionError, match="扫点期间禁止点动"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    # sweep 步骤拒绝
    service2, _robot2, _store2 = _make_service(tmp_path)
    await service2.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service2.confirm_step("anchor")
    await service2.skip_step("tip")
    await service2.confirm_step("sweep")
    assert service2.session_view()["phase"] == "sweep"
    with pytest.raises(HomographySessionError, match="扫点期间禁止点动"):
        await service2.jog(axis="x", direction=1, translation_step_mm=1.0)


@pytest.mark.asyncio
async def test_session_jog_no_session_and_validation(tmp_path):
    """会话内 jog（issue #668）：无会话拒绝；axis/direction/步长参数校验。

    步长校验为步长表首尾闭区间（issue #667 期 4b：统一面板滑块自由值可过，
    白名单粒度退役；超上限依旧拒绝——贴近工件触摸时大步长危险）。"""
    service, robot, _store = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="axis 必须为 x/y/z"):
        await service.jog(axis="roll", direction=1, translation_step_mm=1.0)
    with pytest.raises(HomographySessionError, match="direction"):
        await service.jog(axis="x", direction=2, translation_step_mm=1.0)
    with pytest.raises(HomographySessionError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=0.3)
    with pytest.raises(HomographySessionError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=10.5)
    # 范围内非表内值（统一面板滑块自由整数值）放行
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=7.0)
    assert robot.pose.x == pytest.approx(x0 + 0.007)


@pytest.mark.asyncio
async def test_session_teardown_on_cancel_releases_step_driving(tmp_path):
    """cancel 清会话后步骤驱动与 jog 一并拒绝（会话/游标/运动同生命周期）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.confirm_step("anchor")
    await service.cancel()
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await service.confirm_step("tip")
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)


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
    robot = FakeRobot(ANCHOR_POSE)
    service, _, store = _make_service(
        tmp_path,
        robot=robot,
        detection=FakeDetection(robot, distortion=np.zeros(4)),
    )
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert finish["distortion_gated"] is True
    assert finish["distortion"] == [0.0, 0.0, 0.0, 0.0]
    assert any("不可辨识" in w for w in finish["warnings"])
    stored = store.load()
    assert stored is not None
    assert stored.model.distortion == (0.0, 0.0, 0.0, 0.0)


@pytest.mark.asyncio
async def test_distortion_gate_keeps_strong_distortion(tmp_path):
    """闸保留分支：强畸变合成数据（testkit 真值，零畸变残差 ≫ 解畸变残差，
    改善大 > 噪声）→ 保留畸变 + gated=False。"""
    service, _, _ = _make_service(tmp_path)  # 缺省 FakeDetection = 强畸变真值
    await _run_to_review(service)
    finish = await service.confirm_step("review")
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
    robot = FakeRobot(ANCHOR_POSE)
    service, _, _ = _make_service(
        tmp_path,
        robot=robot,
        detection=FakeDetection(robot, distortion=np.zeros(4)),
        config=_config(image_dir=str(tmp_path), camera_distortion_solve=False),
    )
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["distortion_gated"] is False
    assert finish["distortion"] == [0.0, 0.0, 0.0, 0.0]
    assert any("已配置关闭" in w for w in finish["warnings"])


asyncio.get_event_loop() if False else None  # 保持 asyncio 引用（静态检查用途）


# ─── anchor 自动归中 + 双步长 + 覆盖度警告（issue #670 期 2）───


@pytest.mark.asyncio
async def test_anchor_centers_with_published_model(tmp_path):
    """有模型归中：anchor 后 sweep_base 使模型光轴对准标定块顶面世界 xy；
    z 与姿态保持观察位族；日志记录 camera_model_centered（含归中方式）。"""
    logger = FakeLogger()
    service, robot, store = _make_service(tmp_path, logger=logger)
    store.publish(synthetic_model())
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.confirm_step("anchor")
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    model = store.load().model
    footprint_x_mm, footprint_y_mm = model.optical_footprint_xy(sweep_base, ANCHOR_TOUCH)
    assert (footprint_x_mm / 1000.0, footprint_y_mm / 1000.0) == pytest.approx(BLOCK_XY, abs=5e-4)
    assert sweep_base.z == pytest.approx(SWEEP_OBS.z)
    assert sweep_base.quaternion == SWEEP_OBS.quaternion
    centered_logs = [message for action, message in logger.entries if action == "camera_model_centered"]
    assert centered_logs and "模型光轴" in centered_logs[0]


@pytest.mark.asyncio
async def test_anchor_centers_with_mechanical_fallback_logs(tmp_path):
    """无模型 fallback（首次标定）：日志注明机械偏移口径（残余几 mm 对扫点无影响）。"""
    logger = FakeLogger()
    service, robot, _store = _make_service(tmp_path, logger=logger)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    robot.pose = ANCHOR_POSE
    await service.confirm_step("anchor")
    centered_logs = [message for action, message in logger.entries if action == "camera_model_centered"]
    assert centered_logs and "机械偏移 fallback" in centered_logs[0]
    # sweep_base 已进会话视图（前端恢复用）；未归中前为 null
    assert service.session_view()["sweep_base_pose"] is not None


@pytest.mark.asyncio
async def test_start_view_sweep_base_null_before_anchor(tmp_path):
    """会话视图兼容：anchor 前 sweep_base_pose 为 null（前端按未归中渲染）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    view = service.session_view()
    assert view["sweep_base_pose"] is None
    assert view["grid_step_y_mm"] is None
    # 序列聚合（issue #672 期 3）：anchor 为当前步，四步全在
    assert view["current"] == "anchor"
    assert [(s["id"], s["state"]) for s in view["sequence"]] == [
        ("anchor", "active"),
        ("tip", "pending"),
        ("sweep", "pending"),
        ("review", "pending"),
    ]
    assert view["view"]["jog_allowed"] is True


@pytest.mark.asyncio
async def test_dual_step_sweep_uses_independent_y_step(tmp_path):
    """双步长扫点（issue #670 期 2 可变长宽比）：Y 步长独立于 X 铺开网格。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, grid_step_y_mm=80.0)
    await service.confirm_step("anchor")
    await service.skip_step("tip")
    await service.confirm_step("sweep", {"index": 5})  # 第 1 档 (col +1, row 0)：x 走 X 步长、y 不动
    move = robot.moves[-1]
    assert move.x == pytest.approx(BLOCK_XY[0] + 0.15)
    assert move.y == pytest.approx(BLOCK_XY[1])
    await service.confirm_step("sweep", {"index": 7})  # 第 1 档 (col 0, row +1)：y 走 Y 步长（80mm 而非 150mm）
    move = robot.moves[-1]
    assert move.x == pytest.approx(BLOCK_XY[0])
    assert move.y == pytest.approx(BLOCK_XY[1] + 0.08)
    assert service.session_view()["grid_step_y_mm"] == 80.0


@pytest.mark.asyncio
async def test_finish_coverage_warning_triggers_on_small_grid(tmp_path):
    """覆盖度警告（issue #670 期 2）：小网格（30mm）覆盖半径 < 0.45×图宽 →
    警告不阻断（与期 1 可辨识性闸互补——闸保不犯错，警告引导铺满）。"""
    # 有模型归中：块基准位在主点，覆盖半径 = 网格偏移的像素半径（30mm 网格 ≈240px
    # < 576px 阈值）。无模型 fallback 在合成场景的相机安装偏移下块本就不在主点，
    # 不构成"小网格"语义。
    service, _, store = _make_service(tmp_path)
    store.publish(synthetic_model())
    await _run_to_review(service, grid_step_mm=30.0)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert any("扫点覆盖半径仅" in w for w in finish["warnings"])


@pytest.mark.asyncio
async def test_finish_no_coverage_warning_on_wide_grid(tmp_path):
    """大覆盖网格（150mm × 3 档）：覆盖半径超阈值，不触发覆盖警告。"""
    service, _, _ = _make_service(tmp_path)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert not any("扫点覆盖半径" in w for w in finish["warnings"])
