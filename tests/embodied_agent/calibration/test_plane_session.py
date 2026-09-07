# SPDX-License-Identifier: Apache-2.0
"""PlaneCalibrationService 平面标定序列会话直测（issue #649 模块 2；#672 期 3 PR-B 序列引擎形态）。

直接注入 fake 依赖驱动：前置校验（模块 1 已发布）→ slot 盘面步（必需多点步：
confirm 载荷 action 承载 touch 触摸入账（存档唯一来源）/ capture 原地拍 /
grid_sweep 自动网格扫，逐次推进）→ 缺省 confirm（盘面 = 触摸中位；覆盖不足只警告
不阻断；网格游标归零）→ table 台面步（块顶触摸）→ 缺省 confirm（台面 = 块顶中位
− 块高；sanity 警告不阻断；update_plane_archives 写盘 + 指纹变化）。
检测像素经 camera_model_testkit 投影 oracle 生成（与生产解算数学自洽）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import asyncio  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/vision 目录入 sys.path（camera_model_testkit / color_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SOURCE_OBS,
    FakeContext,
    FakeMotionManager,
    FakeRobot,
    FakeVision,
    FakeWaypoints,
)
from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    WIDTH,
    consistent_detection,
    flange_pose,
    synthetic_model,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.jog import is_valid_jog_step_mm  # noqa: E402
from embodied_agent.calibration.plane.session import (  # noqa: E402
    PLANE_SEQUENCE,
    PlaneCalibrationError,
    PlaneCalibrationService,
)
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.colors import TRAY_COLORS_EN, ZH_TO_EN, to_en  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

# 场景几何（与 test_homography_sweep.py 同源口径）：
# 锚定块顶面接触 = ANCHOR_TOUCH；槽底 = 块顶 − 30mm；台面 = 0.09；块高 = 0.03
SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR_TOUCH  # = 0.03
BLOCK_XY = (0.466, -0.244)  # 源区台面上标定块中心
# 六槽印刷世界位置（85mm 间距，与 homography 会话同源）
SLOT_CENTERS = {en: (0.42 + 0.085 * i, -0.24) for i, en in enumerate(ZH_TO_EN.values())}

# 子动作载荷（#672 期 3 多点步 confirm 形态）
TOUCH = {"action": "touch"}
CAPTURE = {"action": "capture"}
GRID_SWEEP = {"action": "grid_sweep"}


class FakePlaneDetection:
    """平面标定检测 fake：按当帧臂位姿经投影 oracle 生成与生产数学自洽的像素。

    - 阶段 A（TARGET 观察位）：按颜色返回对应槽印刷（槽底平面 30mm 方块）；
    - 阶段 B（SOURCE 观察位）：返回源区台面上的标定块顶（默认已挪到台面；
      block_on_table=False 时返回块顶仍 ≈ 托盘上块顶，供 sanity 警告测试）；
    - 控制口：miss（颜色空检）、multi（颜色强制 N 个检测，同色多检测试）。
    """

    def __init__(self, robot: FakeRobot, *, block_color: str = EN_RED):
        self._robot = robot
        self._block_color = to_en(block_color)
        self.miss: set[str] = set()
        self.multi: dict[str, int] = {}
        self.block_on_table = True
        self.slot_z_offset = 0.0  # 槽印刷估高偏移（交叉校验偏差测试旋钮，issue #660）
        self.calls = 0
        self.last_waypoint: str | None = None  # 最近一次 detect 的 waypoint（档案查询落点断言）

    def detect(self, image, color, waypoint, *, policy=None):
        self.calls += 1
        self.last_waypoint = waypoint
        color_en = to_en(color)
        pose = self._robot.pose
        if color_en in self.miss:
            return ([], "calibrated")
        n = self.multi.pop(color_en, 0)
        center = SLOT_CENTERS[color_en]
        if n:
            # 同色多检：同一槽位返回 n 个方块（疑似托盘上残留物块）
            return (
                [consistent_detection(center, plane_touch_z=SLOT_FLOOR_TOUCH, pose=pose) for _ in range(n)],
                "calibrated",
            )
        if waypoint == SOURCE_AREA_OBS:
            # 阶段 B：只检标定色；块顶 = 台面 + 块高（默认），或托盘上块顶（sanity 场景）
            block_top = TABLE_TOUCH + BLOCK_HEIGHT if self.block_on_table else ANCHOR_TOUCH
            return ([consistent_detection(BLOCK_XY, plane_touch_z=block_top, pose=pose)], "calibrated")
        return (
            [consistent_detection(center, plane_touch_z=SLOT_FLOOR_TOUCH + self.slot_z_offset, pose=pose)],
            "calibrated",
        )


def _config(**overrides) -> AppConfig:
    values = {"vision_backend": "opencv"}
    values.update(overrides)
    return AppConfig(**values)


def _image_file(tmp_path) -> str:
    path = tmp_path / "00_frame.jpeg"
    cv2.imwrite(str(path), np.zeros((960, WIDTH), dtype=np.uint8))
    return str(path)


def _make_service(tmp_path, *, robot=None, detection=None, publish_model: bool = True):
    """组装平面标定服务；默认先发布相机模型（平面存档缺省，模块 1 语义）。"""
    robot = robot or FakeRobot()
    store = CameraModelStore(tmp_path / "camera_model.json")
    if publish_model:
        store.publish(synthetic_model(), plane_archives=None)
        # 让 fake 机器人初始位姿 = 模型标定基准（朝向/位置与 reference 一致）
        ref = store.load().model.reference_pose
        robot.pose = RobotPose(ref.x, ref.y, ref.z, *ref.quaternion)
    service = PlaneCalibrationService(
        robot=robot,
        waypoints=FakeWaypoints(),
        get_context=lambda: FakeContext(FakeVision(_image_file(tmp_path))),
        detection=detection or FakePlaneDetection(robot),
        config=_config(),
        motion=FakeMotionManager(robot),
        camera_model_store=store,
    )
    return service, robot, store


async def _touch_at(robot: FakeRobot, service: PlaneCalibrationService, z: float, step: str = "slot") -> dict:
    """把 fake 臂摆到指定 z（姿态任意——触摸只读 GETPOSE z）并记录一次触摸。"""
    robot.pose = RobotPose(0.4, -0.2, z, *flange_pose().quaternion)
    return await service.confirm_step(step, TOUCH)


@pytest.mark.parametrize(
    ("step_mm", "expected"),
    [
        (0.5, True),  # 闭区间下端点
        (10.0, True),  # 闭区间上端点
        (0.49, False),  # 下端点之外
        (10.01, False),  # 上端点之外（贴近工件触摸大步长危险）
        (7.0, True),  # 区间内非步长表成员（统一面板滑块自由值）
        (0.3, False),
    ],
)
def test_is_valid_jog_step_mm_closed_interval_boundaries(step_mm, expected):
    """L0 纯函数：会话平移步长合法性 = 步长表首尾闭区间（issue #667 期 4b）。

    锁精确端点 0.5/10.0 放行——退化为开区间（</>）时此用例变红。"""
    assert is_valid_jog_step_mm(step_mm) is expected


@pytest.mark.asyncio
async def test_start_requires_published_model(tmp_path):
    """前置校验：模块 1 未发布 → 明确业务错误「请先完成相机模型标定」。"""
    service, _robot, _store = _make_service(tmp_path, publish_model=False)
    with pytest.raises(PlaneCalibrationError, match="请先完成相机模型标定"):
        await service.start(color=EN_RED)


@pytest.mark.asyncio
async def test_start_builds_sequence_and_enters_slot(tmp_path):
    """start 即建序列（PLANE_SEQUENCE 实例化）并进入首步：phase 由游标派生 = slot，
    sequence 聚合含两步中文显示名（前端步骤条数据源）。"""
    service, _robot, _store = _make_service(tmp_path)
    res = await service.start(color=EN_RED)
    assert res["ok"] is True
    assert res["phase"] == "slot"
    view = service.session_view()
    assert view["color"] == EN_RED
    assert [s["id"] for s in view["sequence"]] == [step.id for step in PLANE_SEQUENCE]
    assert [s["label"] for s in view["sequence"]] == ["盘面标定", "台面标定"]
    assert view["sequence"][0]["state"] == "active"
    assert view["sequence"][1]["state"] == "pending"
    assert view["current"] == "slot"


@pytest.mark.asyncio
async def test_slot_floor_is_touch_median(tmp_path):
    """全触摸链（issue #660/#661）：盘面 = 三次触摸中位（抗单次误触）；块高 = anchor − 盘面，
    差分后吸盘压缩量两端相消。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH - 0.001)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH + 0.001)
    res = await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    assert res["slot_touch_count"] == 3
    assert res["done"] is False  # 多点步逐次推进不推游标
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"
    assert res["slot_floor_touch_z"] == pytest.approx(SLOT_FLOOR_TOUCH, abs=1e-9)
    assert res["block_height_m"] == pytest.approx(BLOCK_HEIGHT, abs=1e-9)


@pytest.mark.asyncio
async def test_partial_visibility_tolerated(tmp_path):
    """一帧只看到部分槽（掉 2 色）也正常入账，confirm 只警告不阻断。"""
    robot = FakeRobot()
    detection = FakePlaneDetection(robot)
    detection.miss = {to_en("黄"), to_en("紫")}
    service, robot, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)
    view = service.session_view()
    covered = sum(1 for c in ZH_TO_EN.values() if view["slot_counts"].get(c, 0) > 0)
    assert covered == 4
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"


@pytest.mark.asyncio
async def test_multi_detect_skips_frame_and_warns(tmp_path):
    """一帧某色 ≥2 检测（疑似托盘残留物块）→ 该色当帧不入账 + 警告；下一帧正常入账。"""
    robot = FakeRobot()
    detection = FakePlaneDetection(robot)
    detection.multi[EN_RED] = 2
    service, _robot, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)
    view = service.session_view()
    assert view["slot_counts"].get(EN_RED, 0) == 0
    assert view["slot_skipped"].get(EN_RED, 0) == 1
    assert any("残留物块" in w for w in view["warnings"])
    # 下一帧正常：RED 可入账
    await service.confirm_step("slot", CAPTURE)
    assert service.session_view()["slot_counts"].get(EN_RED, 0) == 1


@pytest.mark.asyncio
async def test_coverage_insufficient_warns_but_not_blocks(tmp_path):
    """覆盖不足（1 槽 / 1 样本）只警告不阻断，仍可确认进入阶段 B。"""
    robot = FakeRobot()
    detection = FakePlaneDetection(robot)
    detection.miss = {to_en(c) for c in ("橙", "黄", "绿", "蓝", "紫")}
    service, robot, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)  # 仅 RED 1 样本
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"  # 不阻断
    assert any("覆盖不足" in w for w in res["warnings"])
    assert any("样本不足" in w for w in res["warnings"])


@pytest.mark.asyncio
async def test_slot_confirm_requires_touch_samples(tmp_path):
    """零触摸确认盘面 → 显式报错（全触摸链后触摸是唯一存档来源，issue #660），
    本步不完成、游标停在 slot。"""
    robot = FakeRobot()
    detection = FakePlaneDetection(robot)
    detection.miss = set(ZH_TO_EN.values())
    service, _robot, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)  # 全空检，无视觉样本（即使有也不再顶存档）
    with pytest.raises(PlaneCalibrationError, match="还没有任何盘面触摸样本"):
        await service.confirm_step("slot")
    assert service.session_view()["phase"] == "slot"


@pytest.mark.asyncio
async def test_table_happy_path_publishes_archives(tmp_path):
    """全触摸链（issue #660/#661）：块顶触摸中位 → 台面 = 块顶 − 块高（差分精确值）；
    写盘平面存档 + 指纹变化；table 步完成即序列完成、会话清空。"""
    service, robot, store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    await _touch_at(robot, service, TABLE_TOUCH + BLOCK_HEIGHT - 0.0005, step="table")
    await _touch_at(robot, service, TABLE_TOUCH + BLOCK_HEIGHT + 0.0005, step="table")
    res = await _touch_at(robot, service, TABLE_TOUCH + BLOCK_HEIGHT, step="table")
    assert res["table_touch_count"] == 3
    res = await service.confirm_step("table")
    assert res["published"] is True
    assert res["table_touch_z"] == pytest.approx(TABLE_TOUCH, abs=1e-9)
    assert res["slot_floor_touch_z"] == pytest.approx(SLOT_FLOOR_TOUCH, abs=1e-9)
    assert service.session_view() == {"active": False}
    stored = store.load()
    assert stored is not None
    assert stored.plane_archives is not None
    assert stored.plane_archives.slot_floor_touch_z == pytest.approx(SLOT_FLOOR_TOUCH, abs=1e-9)
    assert stored.plane_archives.table_touch_z == pytest.approx(TABLE_TOUCH, abs=1e-9)


@pytest.mark.asyncio
async def test_table_sanity_warns_not_blocks(tmp_path):
    """台面 ≥ 盘面 − 3mm（块未挪到源区台面）→ 警告「台面高于盘面」，不阻断仍发布。"""
    service, robot, store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    # 块顶触摸 ≈ 托盘上块顶（未挪走）→ 台面 ≈ 盘面 → 触发 sanity 警告
    await _touch_at(robot, service, ANCHOR_TOUCH, step="table")
    res = await service.confirm_step("table")
    assert res["published"] is True
    assert any("台面高于盘面" in w for w in res["warnings"])
    # 存档仍写入（警告不阻断）
    assert store.load().plane_archives is not None


@pytest.mark.asyncio
async def test_table_confirm_requires_table_samples(tmp_path):
    """阶段 B 无块顶触摸样本 → 显式报错（全触摸链，issue #660），游标停在 table。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    with pytest.raises(PlaneCalibrationError, match="还没有任何块顶触摸样本"):
        await service.confirm_step("table")
    assert service.session_view()["phase"] == "table"


@pytest.mark.asyncio
async def test_grid_sweep_moves_and_accounts_all_slots(tmp_path):
    """自动网格扫：逐点移动+拍照入账；九点全扫完 grid_done，每槽 9 样本。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    res = await service.confirm_step("slot", GRID_SWEEP)
    assert res["index"] == 0
    assert res["grid_done"] is False
    # 网格点移动改变了臂位姿（以观察位为中心平移）
    assert robot.moves
    for _ in range(8):
        res = await service.confirm_step("slot", GRID_SWEEP)
    assert res["grid_done"] is True
    view = service.session_view()
    assert view["grid_done"] is True
    # 槽色严格六色（#1812：TRAY_COLORS_EN——青/粉/棕无槽位，不随 ZH_TO_EN 扩九色）
    assert all(view["slot_counts"].get(c, 0) == 9 for c in TRAY_COLORS_EN)


@pytest.mark.asyncio
async def test_cross5_shape_usable_in_plane_flow(tmp_path):
    """plane 流程 cross5 仍可用（issue #1042 回归）：plane 共用形状注册表只扫点不解算，
    不触 MIN_POINTS_PER_TIER 闸——建会话、网格扫 5 点全部放行并 grid_done。"""
    service, robot, _store = _make_service(tmp_path)
    res = await service.start(color=EN_RED, shape_name="cross5")
    assert res["ok"] is True
    assert res["shape"] == "cross5"
    assert service.session_view()["grid_total"] == 5  # 网格扫按形状点数推进
    for _ in range(4):
        await service.confirm_step("slot", GRID_SWEEP)
    res = await service.confirm_step("slot", GRID_SWEEP)
    assert res["grid_done"] is True
    assert service.session_view()["grid_done"] is True


@pytest.mark.asyncio
async def test_grid_cursor_resets_entering_table_phase(tmp_path):
    """issue #652 回归：阶段 A 扫满 9 点后确认盘面，阶段 B 网格游标必须归零——
    否则阶段 B 网格扫游标越界不可达（前端 planeGridDone 闩锁同源）。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    for _ in range(9):
        await service.confirm_step("slot", GRID_SWEEP)
    assert service.session_view()["grid_done"] is True
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"
    assert res["grid_index"] == 0
    assert res["grid_done"] is False
    # 阶段 B 网格扫可用：以源区观察位为中心逐点移动并入账
    res = await service.confirm_step("table", GRID_SWEEP)
    assert res["index"] == 0
    assert res["grid_done"] is False
    assert abs(robot.moves[-1].x - SOURCE_OBS.x) <= 0.041
    assert abs(robot.moves[-1].y - SOURCE_OBS.y) <= 0.041
    assert service.session_view()["table_sample_count"] == 1
    # 本阶段扫满后再扫 → 明确提示已扫完，而非对用户无意义的序号越界
    for _ in range(8):
        await service.confirm_step("table", GRID_SWEEP)
    with pytest.raises(PlaneCalibrationError, match="已扫完"):
        await service.confirm_step("table", GRID_SWEEP)


@pytest.mark.asyncio
async def test_sequence_cursor_guards(tmp_path):
    """游标守卫：只有当前步骤可驱动——slot 阶段操作 table 步报「不可操作」；
    未知子动作报错；完成后（发布后）再驱动报无会话。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    with pytest.raises(PlaneCalibrationError, match="不可操作"):
        await service.confirm_step("table", TOUCH)
    with pytest.raises(PlaneCalibrationError, match="未知子动作"):
        await service.confirm_step("slot", {"action": "teleport"})
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    await _touch_at(robot, service, TABLE_TOUCH + BLOCK_HEIGHT, step="table")
    await service.confirm_step("table")
    with pytest.raises(PlaneCalibrationError, match="未开始"):
        await service.confirm_step("table", TOUCH)


@pytest.mark.asyncio
async def test_required_step_skip_rejected(tmp_path):
    """plane 两步均为必需（触摸是存档唯一来源，无可选增强件）：skip 被引擎拒绝，
    游标不动。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    with pytest.raises(PlaneCalibrationError, match="不可跳过"):
        await service.skip_step("slot")
    assert service.session_view()["phase"] == "slot"  # 游标未动


@pytest.mark.asyncio
async def test_jog_translation_only_uses_step_table(tmp_path):
    """平移点动：仅 x/y/z、步长校验（首尾闭区间，issue #667 期 4b 统一面板滑块
    自由值可过、超上限拒绝）、旋转不提供；两阶段（slot/table）均放行。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=1.0)
    assert robot.pose.x == pytest.approx(x0 + 0.001)
    with pytest.raises(PlaneCalibrationError, match="axis 必须为 x/y/z"):
        await service.jog(axis="roll", direction=1, translation_step_mm=1.0)
    with pytest.raises(PlaneCalibrationError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=0.3)
    with pytest.raises(PlaneCalibrationError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=10.5)
    with pytest.raises(PlaneCalibrationError, match="direction"):
        await service.jog(axis="x", direction=2, translation_step_mm=1.0)
    # 范围内非表内值（统一面板滑块自由整数值）放行
    x1 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=7.0)
    assert robot.pose.x == pytest.approx(x1 + 0.007)
    # table 步同样放行（触摸就位依赖点动）
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    await service.jog(axis="z", direction=-1, translation_step_mm=1.0)


@pytest.mark.asyncio
async def test_orientation_guard_rejects_capture(tmp_path):
    """每次拍摄校验相机朝向：相对 reference_pose 旋转超 1° → 拒绝（复用 backend 守卫）。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    ref = robot.pose
    robot.pose = RobotPose(ref.x, ref.y, ref.z, *rpy_to_quaternion(0.0, 0.0, math.radians(30.0)))
    with pytest.raises(PlaneCalibrationError, match="朝向"):
        await service.confirm_step("slot", CAPTURE)


@pytest.mark.asyncio
async def test_cancel_discards_session(tmp_path):
    service, _robot, store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)
    res = await service.cancel()
    assert res == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
    assert store.load().plane_archives is None  # 未发布任何平面存档


@pytest.mark.asyncio
async def test_step_request_racing_cancel_returns_business_error(tmp_path):
    """并发竞态回归锁（issue #1053）：步骤驱动方法的会话守卫必须在锁内。

    时序（asyncio.Lock FIFO）：touch 持锁在途（GETPOSE 挂起）→ cancel 排队 →
    步骤请求在锁外通过守卫（此刻会话尚在）后排队 → touch 完成释放锁 → cancel
    获锁 teardown（_runner 置 None）→ 步骤请求获锁。
    修复前：锁外旧会话引用通过守卫后对 None runner 调用 confirm_step →
    AttributeError（REST 层不识别 → 500）；修复后：锁内重查守卫 →
    业务错误「未开始平面标定会话」（API 契约口径）。
    """
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    robot.pose = RobotPose(0.4, -0.2, SLOT_FLOOR_TOUCH, *flange_pose().quaternion)

    in_flight = asyncio.Event()
    release = asyncio.Event()
    original_get_pose = robot.get_pose

    async def gated_get_pose() -> RobotPose:
        """把持锁原子操作挂起在 GETPOSE I/O 上（替身只伪造 I/O 时机）。"""
        in_flight.set()
        await release.wait()
        return await original_get_pose()

    robot.get_pose = gated_get_pose

    touch_task = asyncio.create_task(service.confirm_step("slot", TOUCH))
    await in_flight.wait()  # touch 已获锁在途
    cancel_task = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)  # cancel 排队（FIFO 先于步骤请求）
    step_task = asyncio.create_task(service.confirm_step("slot", TOUCH))
    await asyncio.sleep(0)  # 步骤请求守卫通过后排队在 cancel 之后

    release.set()
    assert (await touch_task)["slot_touch_count"] == 1  # 在途原子操作正常完成
    assert await cancel_task == {"ok": True, "active": False}  # 取消生效清会话
    with pytest.raises(PlaneCalibrationError, match="未开始平面标定会话"):
        await step_task  # 修复前此处为 AttributeError
    assert service.session_view() == {"active": False}


@pytest.mark.asyncio
async def test_slot_detection_uses_session_observation_waypoint(tmp_path):
    """J3：模块 1 在非默认观察位标定（reference_pose 对应自定义点位）→ 阶段 A 槽检测
    颜色档案查询落到该 waypoint，不落到默认 TARGET_AREA_OBS。"""
    robot = FakeRobot()
    # 自定义观察位与模型 reference_pose 同源；默认托盘观察位是别的位姿
    custom_obs = RobotPose(0.1, 0.2, 0.4, *flange_pose().quaternion)
    waypoints = FakeWaypoints(
        {
            "custom_obs": custom_obs,
            TARGET_AREA_OBS: RobotPose(0.5, 0.5, 0.7, *flange_pose().quaternion),
            SOURCE_AREA_OBS: SOURCE_OBS,
        }
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    # 发布 reference_pose = custom_obs 的模型（模块 1 在自定义观察位标定）
    model = synthetic_model()
    from dataclasses import replace

    model = replace(
        model,
        reference_pose=replace(custom_obs, qw=custom_obs.qw, qx=custom_obs.qx, qy=custom_obs.qy, qz=custom_obs.qz),
    )
    store.publish(model, plane_archives=None)
    ref = store.load().model.reference_pose
    robot.pose = RobotPose(ref.x, ref.y, ref.z, *ref.quaternion)
    detection = FakePlaneDetection(robot)
    service = PlaneCalibrationService(
        robot=robot,
        waypoints=waypoints,
        get_context=lambda: FakeContext(FakeVision(_image_file(tmp_path))),
        detection=detection,
        config=_config(),
        motion=FakeMotionManager(robot),
        camera_model_store=store,
    )
    await service.start(color=EN_RED)
    assert service.session_view()["active"] is True
    await service.confirm_step("slot", CAPTURE)
    # 阶段 A 六色逐色 detect 的 waypoint 均为会话实际观察位（custom_obs）
    assert detection.last_waypoint == "custom_obs"


# 静态引用守卫：保持 asyncio 引用（避免误删 import）
def _static_guard():
    assert asyncio.get_event_loop() is not None


@pytest.mark.asyncio
async def test_touch_requires_drop_below_observation(tmp_path):
    """触摸校验（issue #190 同口径）：臂停在观察位高度记录触摸 → 显式报错。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(color=EN_RED)
    # 臂在模型基准（观察位）高度——未下降
    with pytest.raises(PlaneCalibrationError, match="观察位附近"):
        await service.confirm_step("slot", TOUCH)
    # 下降到盘面 → 入账
    res = await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    assert res["slot_touch_count"] == 1


@pytest.mark.asyncio
async def test_cross_check_warns_on_vision_touch_deviation(tmp_path):
    """交叉校验（issue #660）：视觉估高与触摸盘面偏差 >3mm → 警告不阻断，存档以触摸为准。"""
    robot = FakeRobot()
    detection = FakePlaneDetection(robot)
    detection.slot_z_offset = 0.005  # 视觉估高比触摸高 5mm（渗色/漂移场景）
    service, robot, _store = _make_service(tmp_path, robot=robot, detection=detection)
    await service.start(color=EN_RED)
    await service.confirm_step("slot", CAPTURE)  # 视觉样本（偏高 5mm）
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"  # 不阻断
    assert any("视觉估高与触摸盘面偏差" in w for w in res["warnings"])
    assert res["slot_floor_touch_z"] == pytest.approx(SLOT_FLOOR_TOUCH, abs=1e-9)  # 以触摸为准
