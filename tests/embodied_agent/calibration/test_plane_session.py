# SPDX-License-Identifier: Apache-2.0
"""PlaneCalibrationService 平面标定序列会话直测（issue #649 模块 2；#672 期 3 PR-B 序列引擎形态）。

直接注入 fake 依赖驱动（issue #1332 直触基准）：前置校验（模块 1 已发布）→
slot 盘面步（touch 触摸入账，单点一次即合法）→ 缺省 confirm（盘面 = 触摸中位）
→ table 台面步（裸台面直接触摸）→ 缺省 confirm（台面 = 触摸中位直接存档，
不经「块顶 − 块高」推导；sanity 警告不阻断；update_plane_archives 写盘）。
拍照/网格扫交叉校验已随单目估高链退役删除。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import asyncio  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/vision 目录入 sys.path（camera_model_testkit / color_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
)
from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    WIDTH,
    flange_pose,
    synthetic_model,
)

from embodied_agent.calibration.jog import is_valid_jog_step_mm  # noqa: E402
from embodied_agent.calibration.plane.session import (  # noqa: E402
    PLANE_SEQUENCE,
    PlaneCalibrationError,
    PlaneCalibrationService,
)
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.colors import ZH_TO_EN  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402

# 场景几何（与 test_homography_sweep.py 同源口径）：
# 锚定块顶面接触 = ANCHOR_TOUCH；槽底 = 块顶 − 30mm；台面 = 0.09；块高 = 0.03
SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR_TOUCH  # = 0.03
BLOCK_XY = (0.466, -0.244)  # 源区台面上标定块中心
# 六槽印刷世界位置（85mm 间距，与 homography 会话同源）
SLOT_CENTERS = {en: (0.42 + 0.085 * i, -0.24) for i, en in enumerate(ZH_TO_EN.values())}

# 子动作载荷（#672 期 3 多点步 confirm 形态；capture/grid_sweep 已随单目链退役）
TOUCH = {"action": "touch"}


def _config(**overrides) -> AppConfig:
    values = {"vision_backend": "opencv"}
    values.update(overrides)
    return AppConfig(**values)


def _image_file(tmp_path) -> str:
    path = tmp_path / "00_frame.jpeg"
    cv2.imwrite(str(path), np.zeros((960, WIDTH), dtype=np.uint8))
    return str(path)


def _make_service(tmp_path, *, robot=None, publish_model: bool = True):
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
        await service.start()


@pytest.mark.asyncio
async def test_start_builds_sequence_and_enters_slot(tmp_path):
    """start 即建序列（PLANE_SEQUENCE 实例化）并进入首步：phase 由游标派生 = slot，
    sequence 聚合含两步中文显示名（前端步骤条数据源）。"""
    service, _robot, _store = _make_service(tmp_path)
    res = await service.start()
    assert res["ok"] is True
    assert res["phase"] == "slot"
    view = service.session_view()
    assert [s["id"] for s in view["sequence"]] == [step.id for step in PLANE_SEQUENCE]
    assert [s["label"] for s in view["sequence"]] == ["盘面标定", "台面标定"]
    assert view["sequence"][0]["state"] == "active"
    assert view["sequence"][1]["state"] == "pending"
    assert view["current"] == "slot"


@pytest.mark.asyncio
async def test_slot_floor_is_touch_median(tmp_path):
    """直触基准（issue #660/#661/#1332）：盘面 = 触摸中位（单点一次即合法，多点抗单次误触）。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start()
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH - 0.001)
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH + 0.001)
    res = await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    assert res["slot_touch_count"] == 3
    assert res["done"] is False  # 多点步逐次推进不推游标
    res = await service.confirm_step("slot")
    assert res["phase"] == "table"
    assert res["slot_floor_touch_z"] == pytest.approx(SLOT_FLOOR_TOUCH, abs=1e-9)


@pytest.mark.asyncio
async def test_slot_confirm_requires_touch_samples(tmp_path):
    """零触摸确认盘面 → 显式报错（全触摸链后触摸是唯一存档来源，issue #660），
    本步不完成、游标停在 slot。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start()
    with pytest.raises(PlaneCalibrationError, match="还没有任何盘面触摸样本"):
        await service.confirm_step("slot")
    assert service.session_view()["phase"] == "slot"


@pytest.mark.asyncio
async def test_table_happy_path_publishes_archives(tmp_path):
    """直触基准（issue #1332）：裸台面触摸中位直接存档（不经块高推导）；
    写盘平面存档 + 指纹变化；table 步完成即序列完成、会话清空。"""
    service, robot, store = _make_service(tmp_path)
    await service.start()
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    await _touch_at(robot, service, TABLE_TOUCH - 0.0005, step="table")
    await _touch_at(robot, service, TABLE_TOUCH + 0.0005, step="table")
    res = await _touch_at(robot, service, TABLE_TOUCH, step="table")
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
    await service.start()
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    # 台面触摸直接取盘面附近高度（如未撤走托盘）→ 触发 sanity 警告
    await _touch_at(robot, service, ANCHOR_TOUCH, step="table")
    res = await service.confirm_step("table")
    assert res["published"] is True
    assert any("台面高于盘面" in w for w in res["warnings"])
    # 存档仍写入（警告不阻断）
    assert store.load().plane_archives is not None


@pytest.mark.asyncio
async def test_table_confirm_requires_table_samples(tmp_path):
    """阶段 B 无台面触摸样本 → 显式报错（直触基准，issue #1332），游标停在 table。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start()
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    with pytest.raises(PlaneCalibrationError, match="还没有任何台面触摸样本"):
        await service.confirm_step("table")
    assert service.session_view()["phase"] == "table"


@pytest.mark.asyncio
async def test_sequence_cursor_guards(tmp_path):
    """游标守卫：只有当前步骤可驱动——slot 阶段操作 table 步报「不可操作」；
    未知子动作报错；完成后（发布后）再驱动报无会话。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start()
    with pytest.raises(PlaneCalibrationError, match="不可操作"):
        await service.confirm_step("table", TOUCH)
    with pytest.raises(PlaneCalibrationError, match="未知子动作"):
        await service.confirm_step("slot", {"action": "teleport"})
    await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    await service.confirm_step("slot")
    await _touch_at(robot, service, TABLE_TOUCH, step="table")
    await service.confirm_step("table")
    with pytest.raises(PlaneCalibrationError, match="未开始"):
        await service.confirm_step("table", TOUCH)


@pytest.mark.asyncio
async def test_required_step_skip_rejected(tmp_path):
    """plane 两步均为必需（触摸是存档唯一来源，无可选增强件）：skip 被引擎拒绝，
    游标不动。"""
    service, _robot, _store = _make_service(tmp_path)
    await service.start()
    with pytest.raises(PlaneCalibrationError, match="不可跳过"):
        await service.skip_step("slot")
    assert service.session_view()["phase"] == "slot"  # 游标未动


@pytest.mark.asyncio
async def test_jog_translation_only_uses_step_table(tmp_path):
    """平移点动：仅 x/y/z、步长校验（首尾闭区间，issue #667 期 4b 统一面板滑块
    自由值可过、超上限拒绝）、旋转不提供；两阶段（slot/table）均放行。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start()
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
async def test_cancel_discards_session(tmp_path):
    service, _robot, store = _make_service(tmp_path)
    await service.start()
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
    await service.start()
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
async def test_touch_requires_drop_below_observation(tmp_path):
    """触摸校验（issue #190 同口径）：臂停在观察位高度记录触摸 → 显式报错。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start()
    # 臂在模型基准（观察位）高度——未下降
    with pytest.raises(PlaneCalibrationError, match="观察位附近"):
        await service.confirm_step("slot", TOUCH)
    # 下降到盘面 → 入账
    res = await _touch_at(robot, service, SLOT_FLOOR_TOUCH)
    assert res["slot_touch_count"] == 1
