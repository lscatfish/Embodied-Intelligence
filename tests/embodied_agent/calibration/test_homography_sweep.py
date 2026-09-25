# SPDX-License-Identifier: Apache-2.0
"""HomographySweepService 多高度会话序列引擎直测（issue #590；#672 期 3 序列化）。

直接注入 fake 依赖经序列公开接口驱动：start（前置记录 anchor，issue #734）→
confirm(locate)（粗定位 + 归中复检 + 步长反算，逐子阶段推进）→ confirm(sweep)
（多档 × 网格逐点）→ confirm(review)（exclude/重扫/finish 求解 + 质量闸 + 直接
发布模型，平面存档缺省）的游标守卫、越界、质量门与发布链全部在此断言（断言只走
公开接口）。杯尖双触（原 tip 步）已按领域拆出为独立工具标定会话（issue #735，
test_tool_session.py 锁定）；会话内 jog 随 tip 步退役。槽底/台面多拍聚合标定
（issue #649 模块 2）专属测试见 test_plane_session.py。检测像素经 camera_model_testkit
的 cv2 投影 oracle 按当帧臂位姿生成（与生产解算数学自洽，不复刻公式）。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import asyncio  # noqa: E402
import math  # noqa: E402
import sys  # noqa: E402
from dataclasses import replace  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/vision 目录入 sys.path（camera_model_testkit / color_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_BLOCK_XY,
    SWEEP_OBS,
    SWEEP_WAYPOINTS,
    CarriedBlockRobot,
    FakeDetection,
    FakeLogger,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    _config,
    _make_service,
    _run_locate,
    _run_to_review,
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
    project,
    synthetic_model,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.homography.locate import ROUGH_OFFSET_M, auto_grid_steps_mm  # noqa: E402
from embodied_agent.calibration.homography.sweep import HomographySessionError  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

# 场景几何/会话装配随 testkit 单一定义（#672 期 3 / #1821 收敛）；保留短名供断言引用
BLOCK_XY = SWEEP_BLOCK_XY
ANCHOR_POSE = SWEEP_ANCHOR_POSE


class _CenterProjectionDetection:
    """中心点直接投影口径的检测 fake（issue #670 期 2 归中场景配套）。

    consistent_detection 的中心 = 四角投影均值（生产 minAreaRect 同族口径），
    与中心点真投影在远离主点处有 ~0.1~3px 系统差——归中场景网格围绕块、块随
    扫点跨越主点到远端，该口径差随分辨率等比放大。质量闸换算测试要的是
    「jitter 误差主导」，用中心投影口径排除这一干扰（project 是 testkit
    独立 oracle，非生产数学复刻）。distortion 透传投影 oracle（issue #1811：
    零畸变观测配合可辨识性闸收缩，消除子集拟合的畸变过拟合干扰）。
    """

    def __init__(self, robot: FakeRobot, *, distortion=None):
        self._robot = robot
        self._distortion = distortion

    def detect(self, image, color, waypoint, *, policy=None):
        pose = self._robot.pose
        world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
        u, v = project(world, (pose.x, pose.y, pose.z), distortion=self._distortion)[0]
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
    """把投影 oracle 的 1280 基准像素等比缩放到目标分辨率，可叠加逐点随机抖动。

    归一化几何不变（同 HFOV），缩放后与目标分辨率内参自洽；面积按 sx·sy
    平方律缩放（#639 面积口径下估高消费 det["area"]，不随缩放会静默失真）；
    u 向随机抖动制造无法被主点平移吸收的残差，用于把重投影顶进闸区间（issue
    #644）。抖动符号为固定种子随机（issue #1811：旧「检测计数奇偶交替」与焦距
    估计的分层留出 fold（点序号 mod 3）系统性耦合——交替符号在 fold 内失衡，
    6 点/档子集的畸变拟合把符号偏差放大成 30px+ 留出误差；真实检测噪声与扫点
    序号无关，随机化后才既保「不可被主点吸收」又不与 fold 耦合）。
    warmup：前 N 次检测不加抖动（issue #734——locate 归中复检的 4 帧要干净，
    抖动是扫点点对的残差源，不是归中场景的干扰）。
    """

    def __init__(self, base, *, sx: float, sy: float, jitter_px: float = 0.0, warmup: int = 0, seed: int = 1811):
        self._base = base
        self._sx = sx
        self._sy = sy
        self._jitter = jitter_px
        self._warmup = warmup
        self._rng = np.random.default_rng(seed)
        self._i = 0

    def detect(self, image, color, waypoint, *, policy=None):
        detections, status = self._base.detect(image, color, waypoint, policy=policy)
        out = []
        for det in detections:
            jitter = self._jitter if self._i >= self._warmup else 0.0
            sign = 1.0 if self._rng.random() < 0.5 else -1.0
            self._i += 1
            scaled = dict(det)
            scaled["center_u"] = det["center_u"] * self._sx + sign * jitter
            scaled["center_v"] = det["center_v"] * self._sy
            scaled["corners_px"] = [(u * self._sx + sign * jitter, v * self._sy) for u, v in det["corners_px"]]
            scaled["area"] = det["area"] * self._sx * self._sy
            out.append(scaled)
        return (out, status)


class _TierBiasedDetection:
    """中间档（档 1 高度带）检测 u 加恒定偏移：确定性跨档不一致源。

    模拟单档系统检测偏差/方块微动——跨档共享结构列无法吸收单档恒差，重投影
    与跨档一致性同步抬升且随幅度严格线性。issue #1811 定标：替代随机抖动构造
    质量闸换算场景（随机抖动下 6 点/档留出子集的畸变拟合把噪声非线性放大到
    30px+，在估计闸与质量闸之间无稳定窗口；恒偏下子集带同样偏差，留出误差
    ≈ 全量水平、焦距离散度小且确定）。偏移加在缩放后像素（绝对 px），包在
    _ScaledDetection 之外。
    """

    def __init__(self, inner, robot: FakeRobot, base_z: float, bias_px: float):
        self._inner = inner
        self._robot = robot
        self._base_z = base_z
        self._bias_px = bias_px

    def detect(self, image, color, waypoint, *, policy=None):
        detections, status = self._inner.detect(image, color, waypoint, policy=policy)
        # 档 1 判定：法兰 z 落在 base + 0.025~0.075（档距 5cm 配置）；locate 复检
        # （base 高度）与档首探针差分测量均不受偏移影响
        in_tier1 = self._base_z + 0.025 < self._robot.pose.z < self._base_z + 0.075
        out = []
        for det in detections:
            biased = dict(det)
            if in_tier1:
                biased["center_u"] = det["center_u"] + self._bias_px
                biased["corners_px"] = [(u + self._bias_px, v) for u, v in det["corners_px"]]
            out.append(biased)
        return (out, status)


@pytest.mark.asyncio
async def test_start_validations(tmp_path):
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="未示教"):
        await service.start(waypoint="nope", color=EN_RED, grid_step_mm=150.0)
    bad_service, _, _ = _make_service(tmp_path, config=_config(camera_tier_raises_m="0.05,0.10"))
    with pytest.raises(HomographySessionError, match="标准高度"):
        await bad_service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # 每档 <8 点的形状不再提供（issue #1820）：cross5（5 点）已删出注册表、参数化
    # grid2x2（4 点）低于标定选项下限——start 即拒（resolve_shape → LookupError），
    # 0 成本报错引导换形状，不会建会话
    with pytest.raises(HomographySessionError, match="未知网格形状"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, shape_name="cross5")
    with pytest.raises(HomographySessionError, match="低于标定选项下限"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, shape_name="grid2x2")
    assert service.session_view() == {"active": False}  # 拒绝发生在建会话之前


@pytest.mark.asyncio
async def test_start_rejects_shape_without_diagonal_corners(tmp_path, monkeypatch):
    """对角点契约闸（issue #1295）：有对角点以外的形状（十字族）start 即拒绝。

    全局相机模型标定的角点实拍验证（scanner._fit_steps_to_frame）依赖对角点取各轴
    最坏位移；无对角点形状静默跳过验证是兜底网漏洞。注册形状（grid3x3/ring8/
    grid4x4/参数化矩形）全有对角点，本闸兜未来「无对角点」形状——0 成本报错引导
    扩展契约。
    """
    from embodied_agent.calibration.homography.grid_shapes import GRID_SHAPES, GridShape

    class CrossFamily(GridShape):
        name = "test_cross_family"
        label = "测试十字族"

        @property
        def total_points(self) -> int:
            return 9

        def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
            pts = [(0.0, 0.0)]
            for sign in (-1.0, 1.0):
                for half in (0.5, 1.0):
                    pts.append((sign * half * step_x_m, 0.0))
                    pts.append((0.0, sign * half * step_y_m))
            return pts

    monkeypatch.setitem(GRID_SHAPES, CrossFamily.name, CrossFamily())
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(HomographySessionError, match="对角点"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, shape_name=CrossFamily.name)
    assert service.session_view() == {"active": False}  # 拒绝发生在建会话之前


class _FlakyHomographyMotionManager(FakeMotionManager):
    """start_homography 可抛错的 fake（issue #758 回归）：模拟运动会话建立失败。

    issue #735：homography 会话内 jog 随 tip 步退役，_start 不再建立 placement
    运动——运动建立只剩 start_homography 一条路径，失败注入落在其上。
    """

    def __init__(self, robot):
        super().__init__(robot)
        self.fail_homography = True

    async def start_homography(self):
        if self.fail_homography:
            raise RuntimeError("模拟运动 hub 冲突")
        return await super().start_homography()


@pytest.mark.asyncio
async def test_start_motion_failure_cleans_session(tmp_path):
    """运动建立失败对称清理（issue #758）：start_homography 抛错时，已置上的会话
    必须一并清掉——start 报 503 且不留悬挂会话（session_view 非活跃），运动恢复后
    重试可正常开始（而非恒 409 只能 force 强开）。"""
    robot = FakeRobot(ANCHOR_POSE)
    motion = _FlakyHomographyMotionManager(robot)
    service, _, _ = _make_service(tmp_path, robot=robot, motion=motion)
    with pytest.raises(HomographySessionError, match="运动会话建立失败") as exc_info:
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    assert exc_info.value.status_code == 503
    assert service.session_view() == {"active": False}
    motion.fail_homography = False
    result = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    assert result["phase"] == "locate"


@pytest.mark.asyncio
async def test_anchor_min_drop_guard_and_success(tmp_path):
    """anchor 前置到 start（issue #734）：臂停在观察位高度 → start 拒绝（防把相机
    高度当块顶）；降到块顶 → start 记录 anchor 且不移动机器人，首步为 locate。"""
    service, robot, _store = _make_service(tmp_path)
    robot.pose = replace(robot.pose, z=SWEEP_OBS.z)  # 臂抬到观察位高度（z 校验必拒）
    with pytest.raises(HomographySessionError, match="观察位附近"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    # 降到块顶 → start 记录 anchor，不移动机器人，进入归中定位相位（issue #735 序列首步）
    robot.pose = ANCHOR_POSE
    result = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    assert result["phase"] == "locate"
    assert result["anchor"]["z"] == pytest.approx(ANCHOR_TOUCH)
    assert robot.moves == []  # start 不移动机器人
    session = service.session_view()
    assert session["anchor"]["x"] == pytest.approx(BLOCK_XY[0])
    assert session["sweep_base_pose"] is None  # 归中位由 locate 步收尾写入
    assert session["total_points"] == 27  # 3 档 × 9 点


@pytest.mark.asyncio
async def test_sequence_cursor_guards(tmp_path):
    """游标守卫（issue #672 期 3）：只有当前步骤可驱动——未过 locate 时 sweep/review
    拒绝；确认越界点序号报错。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="当前步骤为 locate"):
        await service.confirm_step("sweep")
    await _run_locate(service)
    with pytest.raises(HomographySessionError, match="越界"):
        await service.confirm_step("sweep", {"index": 27})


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
async def test_finish_model_recovers_true_world_xy_with_centered_base(tmp_path):
    """回归（issue #784）：归中扫点基准 base ≠ 示教观察点 obs 时，发布模型对任意
    拍照位姿须把块像素解算回真实世界 xy。求解 reference_pose 若错用 obs，模型
    世界系被整体平移 (base − obs)（本场景 ≈(−90,−60)mm），抓放坐标带恒定系统
    偏差；重投影误差只锁像素↔入账世界点的自洽性，锁不住这个世界系平移，故须
    用投影 oracle 的独立真值断言。"""
    service, _robot, store = _make_service(tmp_path)
    await _run_to_review(service)
    # 前提：本场景标定块不在 obs 光轴落点上，locate 确产生非零归中移位
    base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    assert math.hypot(base.x - SWEEP_OBS.x, base.y - SWEEP_OBS.y) > 0.05
    finish = await service.confirm_step("review")
    assert finish["published"] is True

    model = store.load().model
    # 两个任意拍照位姿（归中扫点位 + 示教观察点）经投影 oracle 生成块像素，
    # transform 须各自恢复真实世界 xy（容差 3mm：四角投影均值口径差 ~1mm 级）
    for pose in (base, SWEEP_OBS):
        det = consistent_detection(BLOCK_XY, plane_touch_z=ANCHOR_TOUCH, pose=pose)
        x_mm, y_mm = model.transform(det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=ANCHOR_TOUCH)
        assert x_mm == pytest.approx(BLOCK_XY[0] * 1000.0, abs=3.0)
        assert y_mm == pytest.approx(BLOCK_XY[1] * 1000.0, abs=3.0)


@pytest.mark.asyncio
async def test_quality_gate_scales_with_image_width(tmp_path):
    """质量闸阈值按图宽换算（issue #644）且基准大幅放宽（#639 复审：10.0px@1280
    名义保留只拦灾难性数据）：2560（闸 20.0px）finish 通过且误差落在（4.0, 20.0]；
    1280（闸 10.0px）对超阈数据被拦。用 4:3 等比分辨率验证换算机制——3:2 非等比
    缩放破坏方形象素假设，不在此测。

    残差源定标史（issue #1811）：原构造「同绝对像素随机抖动」在焦距估计上线后
    两分支均无稳定窗口——6 点/档留出子集的畸变拟合把随机噪声非线性放大（留出
    RMS 30px+ 且随幅度跳变），边缘数据永远先倒在估计闸。现拆为两分支独立构造：
    - 放行分支（2560）：强畸变观测 + 6.5px 随机抖动（warmup 保护 locate 复检帧），
      全量重投影 ~5px 落在 (4,20]，留出验证同步通过（spread ~1.2%、held-out ~17px）；
    - 拦截分支（1280）：零畸变观测 + 档 1 恒偏 26px（_TierBiasedDetection 灾难级
      跨档不一致），全量 ~13px 触质量闸（换算闸值 10.0px），先于估计闸。
    两分支各自确定（固定种子/恒偏），不再依赖边缘数据的运气。

    issue #1863：候选求解（含质量闸）前移到 selfcheck 步——拦截分支的闸错误在
    selfcheck confirm（_run_to_review 内）即抛；放行分支经完整自检舞步后 review
    finish 直接发布（候选缓存复用）。"""

    def build(width, height, focal, *, bias_mode: bool, solve_distortion: bool = True):
        robot = CarriedBlockRobot(ANCHOR_POSE)
        if bias_mode:
            detection = _TierBiasedDetection(
                _ScaledDetection(
                    _CenterProjectionDetection(robot, distortion=np.zeros(4)),
                    sx=width / WIDTH,
                    sy=height / HEIGHT,
                ),
                robot,
                SWEEP_OBS.z,
                bias_px=26.0,
            )
        else:
            detection = _ScaledDetection(
                FakeDetection(robot),
                sx=width / WIDTH,
                sy=height / HEIGHT,
                jitter_px=6.5,
                warmup=4,
            )
        # 每个 build 独立子目录（issue #734：locate 会消费盘中已发布模型——第一组
        # 会话发布的模型若留在原路径，第二组的 locate 会误走模型归中路径）
        isolated = tmp_path / str(width)
        isolated.mkdir()
        service, _, _ = _make_service(
            isolated,
            robot=robot,
            detection=detection,
            config=_config(
                image_dir=str(isolated),
                camera_focal_px=focal,
                camera_distortion_solve=solve_distortion,
            ),
            image_size=(width, height),
        )
        return service

    # 放行：2560 闸 20.0px，~5px 随机抖动数据全链通过（质量闸 + 焦距估计闸）
    service = build(2560, 1920, FOCAL * 2.0, bias_mode=False)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert 4.0 < finish["reprojection_error_px"] <= 20.0  # 抖动未被主点吸收、未超换算闸
    assert finish["intrinsics_estimate"]["status"] == "estimated"

    # 拦截：1280 闸 10.0px，档 1 恒偏 26px 的灾难数据被质量闸拦下（先于估计闸）；
    # 候选求解前移 selfcheck（issue #1863）——闸错误在自检 confirm（_run_to_review 内）即抛
    service = build(1280, 960, FOCAL, bias_mode=True, solve_distortion=False)
    with pytest.raises(HomographySessionError, match="超阈值（10.0px）"):
        await _run_to_review(service)


@pytest.mark.asyncio
async def test_quality_gate_relaxed_admits_normal_data(tmp_path):
    """#639 复审裁决：闸放宽到名义保留——±1.5px 抖动的合格数据（重投影落在
    (1.0, 10.0]，旧 1.0px 闸必拦）在新阈值下 finish 通过；指标仍照常计算与返回。"""

    def build(width, height, focal):
        robot = CarriedBlockRobot(ANCHOR_POSE)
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
    """某档确认点不足（<6）→ 显式报错，不产模型。

    issue #1863：候选求解前移 selfcheck 步——先跑完自检（候选缓存建立），
    掏空后 finish 重解时同样的「确认点不足」闸在 finish 重解路径复现。"""
    service, _robot, _store = _make_service(tmp_path)
    await _run_to_review(service)
    # 掏空第 2 档（点 9..17）中的 5 个 → 剩 4 个 < 6
    for index in range(9, 14):
        service.exclude(index)
    with pytest.raises(HomographySessionError, match="确认点不足"):
        await service.confirm_step("review")


@pytest.mark.asyncio
async def test_review_confirm_guard_before_review(tmp_path):
    """review 步骤在 locate 阶段不可驱动（游标守卫替代旧 phase 守卫）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="当前步骤为 locate"):
        await service.confirm_step("review")


@pytest.mark.asyncio
async def test_required_step_skip_rejected(tmp_path):
    """必需步骤（locate）不可跳（引擎必需/可选声明，规范 §2.2 硬条款 2）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="不可跳过"):
        await service.skip_step("locate")
    assert service.session_view()["phase"] == "locate"  # 游标未动


@pytest.mark.asyncio
async def test_cancel_discards_session(tmp_path):
    service, _robot, store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    await service.confirm_step("sweep")
    result = await service.cancel()
    assert result == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
    assert store.load() is None  # 未发布任何模型


@pytest.mark.asyncio
async def test_sweep_tier_pose_uses_scaled_step(tmp_path):
    """抬高档步距按档首实测比例放大、z 抬到档位高度（#590 spec；#773 起比例改实测——
    光心工作高度不定，不信法兰距离比；手填步长会话只缩放不重算铺满）。
    方向：实测 ratio = 当档 px/m ÷ 基准 px/m < 1（抬高档块像素变小），保持像素覆盖
    步长须反向放大 = 手填值 ÷ ratio。

    issue #734：网格以 locate 归中观察位（sweep_base）为中心铺开——断言基准取
    会话视图里的 sweep_base（不再假定无模型 fallback 下恰为块世界 xy）。
    """
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    await service.confirm_step("sweep", {"index": 4})  # 第 1 档中心点（档内序号 4）
    tier1_move = robot.moves[-1]
    await service.confirm_step("sweep", {"index": 13})  # 第 2 档中心点（9 + 4；档首探针移动在其前）
    tier2_move = robot.moves[-1]
    assert tier1_move.z == pytest.approx(SWEEP_OBS.z)
    assert tier2_move.z == pytest.approx(SWEEP_OBS.z + 0.05)
    # 中心点 = 归中观察位
    assert tier1_move.x == pytest.approx(sweep_base.x)
    assert tier1_move.y == pytest.approx(sweep_base.y)
    assert tier2_move.x == pytest.approx(tier1_move.x, abs=1e-6)  # 中心点偏移为 0
    # 第 2 档步距放大 = 手填值 ÷ 档首实测比例（ratio < 1 → 放大，issue #773）
    ratio = service.session_view()["measured_tier_ratios"][1]
    assert ratio < 1.0  # 场景不变量：抬高档像素尺度变小
    await service.confirm_step("sweep", {"index": 12})  # 第 2 档 (+step, 0) 网格点（9 + 3，蛇形中行逆向）
    offset_move = robot.moves[-1]
    assert offset_move.x == pytest.approx(sweep_base.x + 0.15 / ratio, abs=1e-6)


@pytest.mark.asyncio
async def test_concurrent_start_conflict(tmp_path):
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="进行中"):
        await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    forced = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, force=True)
    assert forced["ok"] is True


@pytest.mark.asyncio
async def test_locate_reachability_gate_blocks_and_recovers(tmp_path):
    """可达性硬闸迁入 locate 步（issue #734/#632）：步长敲定后逐点判定——越界 →
    报错停在 locate（带最大可用步长）；恢复路径 = 取消会话、调小步长重开
    （步长/行列变化必须重开会话，闸文案同口径引导）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=600.0)
    with pytest.raises(HomographySessionError) as exc_info:
        await _run_locate(service)
    message = str(exc_info.value)
    assert "扫点可达性预检未通过" in message
    assert "最大可用值约" in message
    assert service.session_view()["phase"] == "locate"  # 不过闸游标不动

    # 恢复：取消后把臂重新贴回块顶（start 前置 anchor 的 z 校验要求，等同现场重贴
    # 标定块）再按最大可用步长内重开 → locate 通过
    await service.cancel()
    _robot.pose = ANCHOR_POSE
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    result = await _run_locate(service)
    assert result["done"] is True
    assert service.session_view()["phase"] == "sweep"


@pytest.mark.asyncio
async def test_session_teardown_on_cancel_releases_step_driving(tmp_path):
    """cancel 清会话后步骤驱动一并拒绝（会话/游标/运动同生命周期）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.cancel()
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await service.confirm_step("locate")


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
    robot = CarriedBlockRobot(ANCHOR_POSE)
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
    robot = CarriedBlockRobot(ANCHOR_POSE)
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


# ─── locate 归中定位 + 双步长 + 覆盖度警告（issue #734 / #670 期 2）───


@pytest.mark.asyncio
async def test_locate_centers_with_published_model(tmp_path):
    """有模型归中（issue #734）：locate 跳过粗定位直达归中——sweep_base 使模型光轴
    对准标定块顶面世界 xy；z 与姿态保持观察位族；日志记 camera_model_centered。"""
    logger = FakeLogger()
    service, robot, store = _make_service(tmp_path, logger=logger)
    store.publish(synthetic_model())
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    result = await _run_locate(service)
    assert result["done"] is True
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    model = store.load().model
    footprint_x_mm, footprint_y_mm = model.optical_footprint_xy(sweep_base, ANCHOR_TOUCH)
    assert (footprint_x_mm / 1000.0, footprint_y_mm / 1000.0) == pytest.approx(BLOCK_XY, abs=5e-4)
    assert sweep_base.z == pytest.approx(SWEEP_OBS.z)
    assert sweep_base.quaternion == SWEEP_OBS.quaternion
    centered_logs = [message for action, message in logger.entries if action == "camera_model_centered"]
    assert centered_logs and "模型光轴" in centered_logs[0]


@pytest.mark.asyncio
async def test_locate_recenters_anchor_with_published_model(tmp_path):
    """锚定对心（issue #1942）：有模型 locate 先按模型块心重贴并更新会话锚——
    粗贴偏移 XY 被替换为模型解算块心（z 沿锚接触高度）；原语序 = 自由平移 →
    接触段直线贴块 → 直线脱开（#125 接触段直线语义）；日志 camera_model_anchor_centered。"""
    logger = FakeLogger()
    rough_anchor = replace(SWEEP_ANCHOR_POSE, x=SWEEP_ANCHOR_POSE.x + 0.002, y=SWEEP_ANCHOR_POSE.y - 0.001)
    robot = CarriedBlockRobot(rough_anchor)
    motion = FakeMotionManager(robot)
    service, robot, store = _make_service(tmp_path, logger=logger, robot=robot, motion=motion)
    store.publish(synthetic_model())
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    result = await _run_locate(service)
    assert result["done"] is True
    touch_index = motion.calls.index("move_selfcheck_line")
    assert motion.calls[touch_index - 1] == "return_to_base"
    assert motion.calls[touch_index + 1] == "lift_off_line"
    touch_move = robot.moves[touch_index]
    assert touch_move.x == pytest.approx(BLOCK_XY[0], abs=1e-3)
    assert touch_move.y == pytest.approx(BLOCK_XY[1], abs=1e-3)
    assert touch_move.z == pytest.approx(SWEEP_ANCHOR_POSE.z)
    anchor = service.session_view()["anchor"]
    assert anchor["x"] == pytest.approx(BLOCK_XY[0], abs=1e-3)
    assert anchor["y"] == pytest.approx(BLOCK_XY[1], abs=1e-3)
    recentered_logs = [message for action, message in logger.entries if action == "camera_model_anchor_centered"]
    assert recentered_logs and "锚定对心" in recentered_logs[0]


@pytest.mark.asyncio
async def test_locate_centers_with_rough_jacobian(tmp_path):
    """无模型粗定位（首标，issue #734）：3 点解像素雅可比归中——sweep_base 处
    标定块像素落在图像中心容差内（投影 oracle 直接验证「到位」，非机械偏移盲猜）。"""
    logger = FakeLogger()
    service, _robot, _store = _make_service(tmp_path, logger=logger)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    result = await _run_locate(service)
    assert result["done"] is True
    centered_logs = [message for action, message in logger.entries if action == "camera_model_centered"]
    assert centered_logs and "粗定位雅可比" in centered_logs[0]
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
    u, v = project(world, (sweep_base.x, sweep_base.y, sweep_base.z))[0]
    assert math.hypot(u - WIDTH / 2, v - HEIGHT / 2) <= 0.02 * WIDTH  # 复检容差同口径


@pytest.mark.asyncio
async def test_locate_lifts_from_anchor_in_place(tmp_path):
    """贴块直上（现场裁决 2026-09-25）：obs 首 confirm 从 anchor 位直上观测高度——
    XY 保持锚定处（不回示教观察位）、Z/姿态取示教观察位；偏移帧以首帧实测位姿为
    基准（三点样本同基准连续，扫点点位恒等式不被破坏）。
    2026-09-24 追加原语锁：直上必须走 lift_off_line（movel 直线）——movej 关节
    曲线屈臂起步，吸盘脱开块顶前横拖块顶把块推离锚定点（#125 同源）。"""
    robot = CarriedBlockRobot(ANCHOR_POSE)
    motion = FakeMotionManager(robot)
    service, robot, _store = _make_service(tmp_path, robot=robot, motion=motion)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)

    await service.confirm_step("locate")  # obs：直上 + 首帧

    assert motion.calls[-1] == "lift_off_line"
    lift = robot.moves[-1]
    assert lift.z == pytest.approx(SWEEP_OBS.z)
    assert lift.quaternion == SWEEP_OBS.quaternion
    assert lift.x == pytest.approx(ANCHOR_POSE.x)  # XY 不动，不回示教观察位
    assert lift.y == pytest.approx(ANCHOR_POSE.y)
    assert (lift.x, lift.y) != (SWEEP_OBS.x, SWEEP_OBS.y)

    await service.confirm_step("locate")  # offset_x：首帧基准 + X 偏移

    offset_move = robot.moves[-1]
    assert offset_move.x == pytest.approx(ANCHOR_POSE.x + ROUGH_OFFSET_M)
    assert offset_move.y == pytest.approx(ANCHOR_POSE.y)
    assert offset_move.z == pytest.approx(SWEEP_OBS.z)


@pytest.mark.asyncio
async def test_start_view_sweep_base_null_before_locate(tmp_path):
    """会话视图兼容（issue #734/#735/#1863）：locate 前 sweep_base_pose 为 null；
    序列聚合首步为 locate（anchor 已前置 start 记录；#735 拆出 tip 后、#1863 插入
    selfcheck 后序列为 locate → sweep → selfcheck → review 四步）。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    view = service.session_view()
    assert view["sweep_base_pose"] is None
    assert view["grid_step_y_mm"] is None
    assert view["selfcheck"] is None  # 自检未运行（issue #1863）
    # 序列聚合（issue #672 期 3）：locate 为当前步，四步全在（#735 无 tip、#1863 插 selfcheck）
    assert view["current"] == "locate"
    assert [(s["id"], s["state"]) for s in view["sequence"]] == [
        ("locate", "active"),
        ("sweep", "pending"),
        ("selfcheck", "pending"),
        ("review", "pending"),
    ]
    assert view["view"]["jog_allowed"] is False  # locate 归中期间禁止点动


@pytest.mark.asyncio
async def test_dual_step_sweep_uses_independent_y_step(tmp_path):
    """双步长扫点（issue #670 期 2 可变长宽比）：Y 步长独立于 X 铺开网格。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0, grid_step_y_mm=80.0)
    await _run_locate(service)
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    await service.confirm_step("sweep", {"index": 3})  # 第 1 档 (col +1, row 0)（蛇形中行逆向）：x 走 X 步长、y 不动
    move = robot.moves[-1]
    assert move.x == pytest.approx(sweep_base.x + 0.15)
    assert move.y == pytest.approx(sweep_base.y)
    await service.confirm_step("sweep", {"index": 7})  # 第 1 档 (col 0, row +1)：y 走 Y 步长（80mm 而非 150mm）
    move = robot.moves[-1]
    assert move.x == pytest.approx(sweep_base.x)
    assert move.y == pytest.approx(sweep_base.y + 0.08)
    assert service.session_view()["grid_step_y_mm"] == 80.0


@pytest.mark.asyncio
async def test_locate_auto_step_fills_frame(tmp_path):
    """步长自动反算（issue #734；#771 全方向解算 + 块感知动态覆盖）：start 不传步长 →
    locate 按完整方向映射 + 分辨率反算写回——3×3 网格九点全部在画内，最外角点贴近
    「铺满不出画」动态上界（≈0.435×图宽/高 与块感知余量的较小者）。

    斜装合成场景下世界轴与图像轴混合，轴中点不再各自贴满 0.435（旋转安装的固有
    几何，非欠铺）——覆盖由四角点承载，断言角点口径。零畸变观测（distortion=零向量）：
    反算口径是光心附近的局部比例，强畸变真值在远端半径处的非线性位移不是本测试的
    语义（畸变约束正是铺满的目的）。anchor 对准示教位正下方（直上位=旧示教首帧）：
    本测试锁步长反算行为，起点对称化使 J 采样回到光心附近，铺满断言不受贴块
    偏离带来的透视局部化差异干扰（偏离场景由 test_locate_lifts 锁定）。
    """
    robot = FakeRobot(replace(ANCHOR_POSE, x=SWEEP_OBS.x, y=SWEEP_OBS.y))
    service, _, _store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot, distortion=np.zeros(4)))
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=None)
    await _run_locate(service)
    session = service.session_view()
    assert session["grid_step_mm"] > 0 and session["grid_step_y_mm"] > 0
    zero = np.zeros(4)
    best = (0.0, 0.0)
    for (col, row), (u, v) in _project_grid_nine_points(session, distortion=zero):
        assert 0.0 < u < WIDTH and 0.0 < v < HEIGHT, f"点({col},{row}) 出画: ({u:.0f},{v:.0f})"
        if col != 0 and row != 0:
            best = (max(best[0], abs(u - WIDTH / 2)), max(best[1], abs(v - HEIGHT / 2)))
    # L1 只锁行为（九点在画 + 显著铺满）；覆盖上界精确数值由 L0 纯数学用例锁定
    assert best[0] > 0.3 * WIDTH and best[1] > 0.3 * HEIGHT


# ─── issue #771：步长自动反算全方向解算 + 块感知动态覆盖 ───


def _worst_corner_displacement(jacobian, step_x_mm, step_y_mm, max_index_x, max_index_y):
    """四角点最坏像素位移（|Δu|, |Δv|）——「±列/±行四组合取尽符号后同轴绝对值叠加」
    是 issue #771 裁决方案的约束语义本身（spec 的测试化表达，独立推导，非生产公式复刻）。"""
    sx, sy = step_x_mm / 1000.0, step_y_mm / 1000.0
    worst_u = max_index_x * abs(jacobian[0][0]) * sx + max_index_y * abs(jacobian[0][1]) * sy
    worst_v = max_index_x * abs(jacobian[1][0]) * sx + max_index_y * abs(jacobian[1][1]) * sy
    return worst_u, worst_v


def _project_grid_nine_points(session, *, distortion, roll_deg: float = 0.0):
    """L1 端到端共用脚手架：按会话写回的步长与归中基准，经投影 oracle 逐点投影
    3×3 网格九点的块像素位置，返回 [((col, row), (u, v)), ...]。"""
    step_x_m = session["grid_step_mm"] / 1000.0
    step_y_m = session["grid_step_y_mm"] / 1000.0
    sweep_base = RobotPose.from_dict(session["sweep_base_pose"])
    world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
    return [
        (
            (col, row),
            project(
                world,
                (sweep_base.x + col * step_x_m, sweep_base.y + row * step_y_m, sweep_base.z),
                distortion=distortion,
                roll_deg=roll_deg,
            )[0],
        )
        for col in (-1, 0, 1)
        for row in (-1, 0, 1)
    ]


def test_auto_grid_steps_axis_aligned_regression():
    """轴对齐回归（#771 重构不破旧语义）：J 对角 → 各轴独立按覆盖目标反算，与旧公式同值。"""
    step_x, step_y = auto_grid_steps_mm(
        ((2000.0, 0.0), (0.0, -3000.0)),
        image_size=(1280, 960),
        max_index_x=1.0,
        max_index_y=1.0,
    )
    assert step_x == pytest.approx(0.435 * 1280 / 2000.0 * 1000.0)
    assert step_y == pytest.approx(0.435 * 960 / 3000.0 * 1000.0)


def test_auto_grid_steps_rotated_mount_90deg():
    """旋转 90° 安装（#771 现场实锤）：世界 X 落在图 v 轴、世界 Y 落在图 u 轴——
    X 步长必须按图高半程反算，否则含 X 偏移的点全部出画（本次 bug 原貌）。"""
    jacobian = ((0.0, -2000.0), (3000.0, 0.0))  # 世界 X→+v 3000px/m；世界 Y→−u 2000px/m
    step_x, step_y = auto_grid_steps_mm(jacobian, image_size=(1280, 960), max_index_x=1.0, max_index_y=1.0)
    assert step_x == pytest.approx(0.435 * 960 / 3000.0 * 1000.0)  # 按图高反算
    assert step_y == pytest.approx(0.435 * 1280 / 2000.0 * 1000.0)  # 按图宽反算
    worst_u, worst_v = _worst_corner_displacement(jacobian, step_x, step_y, 1.0, 1.0)
    assert worst_u <= 0.435 * 1280 + 1e-6
    assert worst_v <= 0.435 * 960 + 1e-6


def test_auto_grid_steps_arbitrary_angle_corners_in_frame():
    """任意斜装（37°）：四角点像素位移在 u/v 两轴都不越覆盖半径，且至少一轴贴满
    （不保守收缩——铺满语义在任意安装转角下成立）。"""
    theta = math.radians(37.0)
    mag = 2500.0
    jx = (mag * math.cos(theta), mag * math.sin(theta))
    jy = (-mag * math.sin(theta), mag * math.cos(theta))
    jacobian = ((jx[0], jy[0]), (jx[1], jy[1]))
    step_x, step_y = auto_grid_steps_mm(jacobian, image_size=(1280, 960), max_index_x=1.0, max_index_y=1.0)
    worst_u, worst_v = _worst_corner_displacement(jacobian, step_x, step_y, 1.0, 1.0)
    assert worst_u <= 0.435 * 1280 + 1e-6
    assert worst_v <= 0.435 * 960 + 1e-6
    assert max(worst_u / (0.435 * 1280), worst_v / (0.435 * 960)) == pytest.approx(1.0, rel=1e-3)


def test_auto_grid_steps_block_aware_margin():
    """块感知动态覆盖（#771「铺满」语义）：块大（拍照近）时覆盖半径被
    「半图宽 − 块半宽 − 余量」收紧，整块色块连余量不出画。"""
    step_x, _step_y = auto_grid_steps_mm(
        ((2000.0, 0.0), (0.0, -3000.0)),
        image_size=(1280, 960),
        max_index_x=1.0,
        max_index_y=1.0,
        block_extent_px=(300.0, 200.0),
    )
    radius_u = 640.0 - 300.0 - 0.02 * 1280  # 314.4px，低于理想覆盖 556.8px
    assert step_x == pytest.approx(radius_u / 2000.0 * 1000.0)


def test_auto_grid_steps_block_overflow_raises():
    """块过大（过近）致余量后无可放半径 → 显式报错，不静默放行出画。"""
    with pytest.raises(ValueError, match="余量"):
        auto_grid_steps_mm(
            ((2000.0, 0.0), (0.0, -3000.0)),
            image_size=(1280, 960),
            max_index_x=1.0,
            max_index_y=1.0,
            block_extent_px=(620.0, 0.0),
        )


@pytest.mark.asyncio
async def test_locate_auto_step_rotated_mount_keeps_all_points_in_frame(tmp_path):
    """旋转安装端到端（issue #771 现场复现）：相机绕光轴 90° 安装时，自动步长扫出的
    3×3 网格九点位块像素全部留在画内且仍铺满（修复前仅中间一列 3 点在画，标定无法收口）。"""
    robot = FakeRobot(ANCHOR_POSE)
    detection = FakeDetection(robot, distortion=np.zeros(4), roll_deg=90.0)
    service, _, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=None)
    await _run_locate(service)
    zero = np.zeros(4)
    best = (0.0, 0.0)
    for (col, row), (u, v) in _project_grid_nine_points(service.session_view(), distortion=zero, roll_deg=90.0):
        assert 0.0 < u < WIDTH and 0.0 < v < HEIGHT, f"点({col},{row}) 出画: ({u:.0f},{v:.0f})"
        best = (max(best[0], abs(u - WIDTH / 2)), max(best[1], abs(v - HEIGHT / 2)))
    # L1 只锁行为（旋转安装下九点在画 + 显著铺满）；覆盖上界精确数值由 L0 锁定
    assert best[0] > 0.3 * WIDTH and best[1] > 0.3 * HEIGHT


# ─── issue #773：抬高档步长每档独立实测 ───

# 光心相对法兰的加高偏移（z 方向 0.10m）：档 3 法兰距离比（0.40/0.30 = 1.333）与
# 光心真实比例（(0.40+0.10)/(0.30+0.10) = 1.25）拉开 6%+，足以区分两种档间放大口径；
# 再大（0.24m）会被可达性硬闸先行拦下（#632 闸按法兰口径预估，保守方向安全）。
# 注意：合成场景的 2% 余量吸收了 6% 过放，旧代码下 27 点仍在画——本测试的红色锁定点
# 是「步长口径 = 光心实测比例」本身，「27 点在画」是行为保险
_TIER_CAM_OFFSET = np.array([0.10, 0.05, 0.10])


def _oracle_px_per_m(flange_xyz, *, cam_offset) -> float:
    """投影 oracle 实测某拍照位姿下的像素-per-米（40mm 世界 X 位移的像素位移）。
    独立于生产数学的真值来源（与待测代码不共享任何实现）。"""
    zero = np.zeros(4)
    world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
    p0 = project(world, flange_xyz, distortion=zero, cam_offset=cam_offset)[0]
    p1 = project(world, (flange_xyz[0] + 0.04, flange_xyz[1], flange_xyz[2]), distortion=zero, cam_offset=cam_offset)[0]
    return float(math.hypot(p1[0] - p0[0], p1[1] - p0[1]) / 0.04)


@pytest.mark.asyncio
async def test_sweep_raised_tier_steps_measured_at_tier_height(tmp_path):
    """抬高档步长每档实测（issue #773 现场复现）：光心 ≠ 法兰（安装偏移未知且不定）时，
    法兰高度距离比会过放大高档步长（现场 +10cm 档过放 12.3%，外围 6 点出画）。修复后
    抬高档首点前在该档高度做已知偏移实测像素尺度并按实测重算步长——三档 27 点的块
    像素全部在画内，且高档步长贴近光心真实比例（与法兰距离比 1.25 可区分）。"""
    robot = FakeRobot(ANCHOR_POSE)
    detection = FakeDetection(robot, distortion=np.zeros(4), cam_offset=_TIER_CAM_OFFSET)
    service, _, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=None)
    await _run_locate(service)
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    zero = np.zeros(4)
    for index in range(27):
        await service.confirm_step("sweep", {"index": index})
        u, v = project(
            np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]]),
            (robot.pose.x, robot.pose.y, robot.pose.z),
            distortion=zero,
            cam_offset=_TIER_CAM_OFFSET,
        )[0]
        assert 0.0 < u < WIDTH and 0.0 < v < HEIGHT, f"点 {index}（档 {index // 9 + 1}）出画: ({u:.0f},{v:.0f})"
    # 每档实测尺度比例 = 光心真实比例（oracle 独立真值）：实测比例 = 当档 px/m ÷ 基准
    # px/m，须贴近 oracle 实测值，且与法兰距离比（1.333/1.647）显著可区分。
    # 步长本身会再经角点实拍验证收缩（透视非线性兜底），不作比例断言对象。
    ratios = service.session_view()["measured_tier_ratios"]
    for tier_index, raise_m in ((1, 0.05), (2, 0.10)):
        expected = _oracle_px_per_m(
            (sweep_base.x, sweep_base.y, sweep_base.z + raise_m), cam_offset=_TIER_CAM_OFFSET
        ) / _oracle_px_per_m((sweep_base.x, sweep_base.y, sweep_base.z), cam_offset=_TIER_CAM_OFFSET)
        assert ratios[tier_index] == pytest.approx(expected, rel=0.05), f"档 {tier_index + 1} 实测比例偏离光心真值"
    # 档 3 是可区分性锚点（_TIER_CAM_OFFSET 设计：光心 1.25 vs 法兰 1.333 拉开 6%+）
    flange_ratio_tier3 = (sweep_base.z + 0.10 - ANCHOR_TOUCH) / (sweep_base.z - ANCHOR_TOUCH)
    assert abs(ratios[2] - flange_ratio_tier3**-1) > 0.03, "档 3 实测比例不可与法兰口径区分"


@pytest.mark.asyncio
async def test_sweep_tier_probe_detection_failure_raises(tmp_path):
    """档首实测失败语义（#773，无兜底）：抬高档实测帧检测不到色块 → 显式报错，
    不静默退回法兰距离比。"""

    class _FailAboveBaseDetection:
        """抬高档（z 高于基准观察位）一律空检的包装 fake。"""

        def __init__(self, inner, robot: FakeRobot, base_z: float):
            self._inner = inner
            self._robot = robot
            self._base_z = base_z

        def detect(self, image, color, waypoint, *, policy=None):
            if self._robot.pose.z > self._base_z + 0.01:
                return ([], "calibrated")
            return self._inner.detect(image, color, waypoint, policy=policy)

    robot = FakeRobot(ANCHOR_POSE)
    inner = FakeDetection(robot, distortion=np.zeros(4))
    service, _, _store = _make_service(
        tmp_path, robot=robot, detection=_FailAboveBaseDetection(inner, robot, SWEEP_OBS.z)
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=None)
    await _run_locate(service)
    for index in range(9):
        await service.confirm_step("sweep", {"index": index})
    with pytest.raises(HomographySessionError, match="实测"):
        await service.confirm_step("sweep", {"index": 9})  # 档 2 首点触发档首实测


@pytest.mark.asyncio
async def test_sweep_tier_step_scale_override_skips_probe(tmp_path):
    """固定倍率覆盖（camera_tier_step_scale>0，US23 物理常数进配置）：不做档首实测，
    高档步长 = 基准 × 固定倍率（旧语义零变化）。"""
    robot = FakeRobot(ANCHOR_POSE)
    detection = FakeDetection(robot, distortion=np.zeros(4))
    service, _, _store = _make_service(
        tmp_path, robot=robot, detection=detection, config=_config(image_dir=str(tmp_path), camera_tier_step_scale=1.2)
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    sweep_base = RobotPose.from_dict(service.session_view()["sweep_base_pose"])
    await service.confirm_step("sweep", {"index": 10})  # 档 2 点 2 = (0, -step)
    move = robot.moves[-1]
    assert move.x == pytest.approx(sweep_base.x)
    assert move.y == pytest.approx(sweep_base.y - 0.15 * 1.2)
    assert move.z == pytest.approx(sweep_base.z + 0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize("scale_config", [{}, {"camera_tier_step_scale": 1.2}])
async def test_sweep_index_rescan_keeps_cursor(tmp_path, scale_config):
    """回归（issue #1041）：sweep 期带 index 重扫「不动游标」契约。

    旧实现 scan 无条件写 session.tier_index = 目标档（仅缺省路径恒为 no-op），
    index 路径（重扫）把档位游标带到目标档——跨档前跳后缺省扫点从错误档继续、
    前档残留 pending 无法 finish；跨档后跳则已扫点被重复执行。修复后重扫不得
    改写 (tier_index, point_index)。固定倍率（scale>0）与档首实测两条步长裁决
    路径一并锁定。
    """
    service, _robot, _store = _make_service(tmp_path, config=_config(image_dir=str(tmp_path), **scale_config))
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    await service.confirm_step("sweep")  # 缺省扫点推进游标到 (档 0, 点 1)
    assert service.session_view()["tier_index"] == 0
    assert service.session_view()["point_index"] == 1

    # 跨档前跳重扫：档 2 中心点（2×9+4=22）——返回目标档信息，但游标不得改写
    resweep = await service.confirm_step("sweep", {"index": 22})
    assert resweep["tier_index"] == 2
    assert service.session_view()["tier_index"] == 0
    assert service.session_view()["point_index"] == 1

    # 跨档后跳重扫：档 0 点 0——游标仍不得改写
    await service.confirm_step("sweep", {"index": 0})
    assert service.session_view()["tier_index"] == 0
    assert service.session_view()["point_index"] == 1

    # 缺省扫点继续从原游标推进（重扫没把游标带跑）：下一缺省扫 = 档 0 点 1
    result = await service.confirm_step("sweep")
    assert result["tier_index"] == 0
    assert service.session_view()["tier_index"] == 0
    assert service.session_view()["point_index"] == 2


@pytest.mark.asyncio
async def test_selfcheck_dance_uses_line_moves_only(tmp_path):
    """斜角自检抓放全程直线原语（2026-09-24 现场回归锁）：舞步六段必须走
    move_selfcheck_line（movel）——movej 关节曲线在降压末段刮蹭块顶、释放后
    抬升拖拽刚放下的块，直接污染残差 r 与解出的 e（issue #125 撞机教训同源；
    旧实现误用扫点网格的 move_sweep 原语）。"""
    robot = CarriedBlockRobot(SWEEP_ANCHOR_POSE)
    motion = FakeMotionManager(robot)
    service, _, _ = _make_service(tmp_path, robot=robot, motion=motion)
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    for _ in range(start["total_points"]):
        if (await service.confirm_step("sweep"))["phase"] == "selfcheck":
            break
    dance_begin = len(motion.calls)
    await service.confirm_step("selfcheck")
    dance = motion.calls[dance_begin:]
    # 抓放段只允许直线原语（每轮舞步 6 段；预旋/校正复测会叠加整数轮），
    # 观察往返 return_to_base 是自由空间移动不受限
    assert set(dance) == {"return_to_base", "move_selfcheck_line", "move_selfcheck_rotate"}
    # 每轮舞步 5 平移直线段 + 1 旋转直线段（2026-09-25 旋转段独立原语后）；
    # 预旋/校正复测叠加整数轮
    assert dance.count("move_selfcheck_line") % 5 == 0
    assert dance.count("move_selfcheck_rotate") == dance.count("move_selfcheck_line") // 5
    assert dance.count("move_selfcheck_line") >= 5
    assert "move_sweep" not in dance


@pytest.mark.asyncio
async def test_selfcheck_skippable_finish_publishes_with_warning(tmp_path):
    """斜角自检跳过通道（操作者裁决，与 finish force 发布同族）：skip 推进进
    review、序列状态记 skipped、selfcheck 存档为 None；finish 正常发布且
    warnings 复述跳过（e 未反解，模型保留锚定对心常量偏移）。"""
    service, _robot, _store = _make_service(tmp_path)
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    for _ in range(start["total_points"]):
        if (await service.confirm_step("sweep"))["phase"] == "selfcheck":
            break
    result = await service.skip_step("selfcheck")
    assert result["skipped"] is True
    view = service.session_view()
    assert view["phase"] == "review"
    assert [(s["id"], s["state"]) for s in view["sequence"]] == [
        ("locate", "done"),
        ("sweep", "done"),
        ("selfcheck", "skipped"),
        ("review", "active"),
    ]
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert finish["selfcheck"] is None
    assert any("斜角自检被跳过" in w for w in finish["warnings"])


@pytest.mark.asyncio
async def test_sweep_cross_tier_rescan_then_full_finish(tmp_path):
    """跨档重扫不破坏后续缺省扫点（issue #1041 失败链回归）。

    sweep 期档 0 扫 2 点后跨档前跳重扫档 2，随后缺省扫点须把全部档扫完进
    selfcheck/review 且 finish 通过——旧实现游标被带走到档 2，档 0/档 1 残留
    pending，流程提前 done，finish 必报「第 X 档确认点不足」恒败，整场标定作废重来。
    """
    service, _robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    await service.confirm_step("sweep")
    await service.confirm_step("sweep")
    assert service.session_view()["point_index"] == 2  # 档 0 已扫 2 点
    await service.confirm_step("sweep", {"index": 22})  # 跨档前跳重扫档 2
    assert service.session_view()["tier_index"] == 0  # 游标不被带走
    for _ in range(30):
        result = await service.confirm_step("sweep")
        if result["phase"] == "selfcheck":
            break
    else:
        raise AssertionError("sweep 未在预期轮数内推进到 selfcheck")
    await service.confirm_step("selfcheck")  # 干净场景自检通过（issue #1863）
    assert service.session_view()["phase"] == "review"
    finish = await service.confirm_step("review")
    assert finish["published"] is True


@pytest.mark.asyncio
async def test_sweep_corner_fit_persistent_out_of_frame_raises(tmp_path):
    """角点实拍验证失败语义（#773，无兜底）：抬高档角点持续出画（收缩 3 轮仍出画）→
    显式报错，不静默放行出画的步长。虚拟小画幅 fake：块中心落在中央 40% 画幅带外即
    空检——档中心与 ±40mm 探针帧在带内（探针可测），铺满真实画幅的角点恒在带外
    （等比收缩 0.9³ 也不足以收进带内）。档 0 不验证（保持空检记 skipped 语义，#94/#129）。"""

    class _VirtualSmallFrameDetection:
        """armed 后按虚拟小画幅（中央 40% 带）判定：块中心出带即返回空检。"""

        def __init__(self, inner):
            self._inner = inner
            self.armed = False

        def detect(self, image, color, waypoint, *, policy=None):
            detections, status = self._inner.detect(image, color, waypoint, policy=policy)
            if not self.armed:
                return detections, status
            out = []
            for det in detections:
                if 0.3 * WIDTH <= det["center_u"] <= 0.7 * WIDTH and 0.3 * HEIGHT <= det["center_v"] <= 0.7 * HEIGHT:
                    out.append(det)
            return out, status

    robot = FakeRobot(ANCHOR_POSE)
    detection = _VirtualSmallFrameDetection(FakeDetection(robot, distortion=np.zeros(4)))
    service, _, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=None)
    await _run_locate(service)
    detection.armed = True  # locate 完成后再生效（locate 阶段检测行为不变）
    for index in range(9):
        await service.confirm_step("sweep", {"index": index})  # 档 1（角点出带记 skipped，不阻断）
    with pytest.raises(HomographySessionError, match="出画"):
        await service.confirm_step("sweep", {"index": 9})  # 档 2 首点：探针在带内可测，角点验证收缩 3 轮仍出画


@pytest.mark.asyncio
async def test_locate_recheck_converges_after_corrections(tmp_path):
    """复检正向路径（issue #734 测试要点）：首轮回检超容差 → 按当前帧修正 →
    衰减偏置逐轮吸收（50px → 修 → 30px → 修 → 20px 进容差）→ 收敛通过。

    修正过冲由衰减序列保证收敛（恒定偏置会被完全吸收，冻结偏置永不收敛，
    见负向测试）；locate_rounds 记录实际修正轮数。"""

    class _DecayingBiasDetection:
        """复检帧（第 4 次检测起）按衰减表加偏置，耗尽后归零。"""

        def __init__(self, inner, biases=(50.0, 20.0)):
            self._inner = inner
            self._biases = list(biases)
            self.calls = 0

        def detect(self, image, color, waypoint, *, policy=None):
            detections, status = self._inner.detect(image, color, waypoint, policy=policy)
            self.calls += 1
            bias = self._biases.pop(0) if self.calls > 3 and self._biases else 0.0
            out = []
            for det in detections:
                biased = dict(det)
                biased["center_u"] = det["center_u"] + bias
                out.append(biased)
            return (out, status)

    robot = FakeRobot(ANCHOR_POSE)
    service, _, _store = _make_service(tmp_path, robot=robot, detection=_DecayingBiasDetection(FakeDetection(robot)))
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    result = await _run_locate(service)
    assert result["done"] is True
    assert result["locate_rounds"] == 2  # 两轮修正后第三轮复检收敛（50→30→20px 衰减吸收）


@pytest.mark.asyncio
async def test_locate_recheck_rejects_when_not_converging(tmp_path):
    """归中复检不收敛（issue #734）：复检帧像素冻结（移位后检测像素不随之变化，
    模拟相机卡死/检测异常）→ 修正 MAX_RECHECK_ROUNDS 轮后显式报错，不静默放行。
    （恒定偏置会被修正正常吸收，只有「移位无响应」才构成不收敛。）"""

    class _FrozenAfterRoughDetection:
        """前 3 帧（粗定位）走真实投影 oracle，之后返回冻结像素（光心 +200px）。"""

        def __init__(self, inner):
            self._inner = inner
            self.calls = 0

        def detect(self, image, color, waypoint, *, policy=None):
            self.calls += 1
            if self.calls <= 3:
                return self._inner.detect(image, color, waypoint, policy=policy)
            det = {
                "center_u": WIDTH / 2 + 200.0,
                "center_v": HEIGHT / 2,
                "corners_px": [(0.0, 0.0)] * 4,
                "angle_deg": 0.0,
                "area": 900.0,
            }
            return ([det], "calibrated")

    robot = FakeRobot(ANCHOR_POSE)
    service, _, _store = _make_service(
        tmp_path, robot=robot, detection=_FrozenAfterRoughDetection(FakeDetection(robot))
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="仍未收敛"):
        await _run_locate(service)


@pytest.mark.asyncio
async def test_locate_zero_detection_aborts(tmp_path):
    """粗定位检测不到色块 → 显式报错（提示确认视野/采样），不兜底。"""
    robot = FakeRobot(ANCHOR_POSE)
    detection = FakeDetection(robot)
    detection.fail_calls.add(0)  # 首帧（观察位粗定位帧）掉检
    service, _, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    with pytest.raises(HomographySessionError, match="未检测到"):
        await service.confirm_step("locate")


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


@pytest.mark.asyncio
async def test_finish_workspace_extrapolation_warning_on_far_anchor(tmp_path):
    """工作区外推警告（2026-09-25 红块事故复盘）：扫点网格中心（= anchor 直上位）
    距两示教观察位均超 15cm → 源区/托盘可能出网格，警告不阻断。

    直上口径只消费示教位 Z/姿态（XY 取当前位），站位 XY 挪远不影响流程几何；
    真机事故对应：标定块摆 (−0.447,0.065)、托盘在 (−0.52,0.26)——红/橙槽出
    网格 30~140mm，逐检测 z 解算按位漂移。"""
    far_stations = {
        name: replace(pose, x=pose.x + 0.25)
        for name, pose in SWEEP_WAYPOINTS.items()
        if name in (SOURCE_AREA_OBS, TARGET_AREA_OBS)
    }
    service, _, _ = _make_service(tmp_path, waypoints=FakeWaypoints({**SWEEP_WAYPOINTS, **far_stations}))
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert any("源区/托盘可能落在网格外" in w for w in finish["warnings"])


@pytest.mark.asyncio
async def test_finish_no_workspace_warning_when_anchor_near_station(tmp_path):
    """锚定紧邻示教观察位（缺省合成几何 14mm）：不触发工作区外推警告。"""
    service, _, _ = _make_service(tmp_path)
    await _run_to_review(service)
    finish = await service.confirm_step("review")
    assert not any("源区/托盘可能落在网格外" in w for w in finish["warnings"])
