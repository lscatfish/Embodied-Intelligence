# SPDX-License-Identifier: Apache-2.0
"""ToolCalibrationService 杯尖偏心双触会话直测（issue #735，从 homography 序列拆出）。

直接注入 fake 依赖经序列公开接口驱动：start（旁路记录 anchor，z 校验复用
``calibration/anchor.py`` 公共原语）→ prepare/confirm(tip 双触) / skip(tip) →
落盘发布 + 失效链回调 → end 收口的游标守卫、z 窗口守卫、解算守卫拒收清空重触、
会话内 jog（仅 tip 放行、仅平移）与已落盘删除全部在此断言（断言只走公开接口）。
触摸位姿由已知偏心真值 w 按生产同口径（P = 法兰 + Rz(rz)·w）合成，不复刻解算公式；
解算数学本身的守卫边界锁在 test_cup_eccentricity.py（分层模型：同一生产数学只锁一层）。
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

# tests/vision 目录入 sys.path（camera_model_testkit 共享符号，testkit 依赖它）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_OBS,
    SWEEP_WAYPOINTS,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    synthesize_tip_touch_poses,
)
from camera_model_testkit import ANCHOR_TOUCH  # noqa: E402

from embodied_agent.calibration.tool import (  # noqa: E402
    ToolCalibrationError,
    ToolCalibrationService,
    ToolCalibrationStore,
)
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.compensation_math import RigidCorrection, apply_correction  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

ANCHOR_POSE = SWEEP_ANCHOR_POSE


class _FlakyMotionManager(FakeMotionManager):
    """start_placement 可抛错的 fake（issue #758 对称清理语义在 tool 会话的回归）。"""

    def __init__(self, robot):
        super().__init__(robot)
        self.fail_placement = True

    async def start_placement(self):
        if self.fail_placement:
            raise RuntimeError("模拟运动 hub 冲突")
        return await super().start_placement()


def _make_service(tmp_path, *, robot=None, motion=None, on_change=None, verticality_provider=None, is_task_busy=None):
    """装配服务 + 依赖（缺省臂位 = ANCHOR_POSE：start 时吸盘已贴到标定块顶面中心）。"""
    robot = robot or FakeRobot(ANCHOR_POSE)
    store = ToolCalibrationStore(calibration_root=tmp_path / "calibration")
    service = ToolCalibrationService(
        robot=robot,
        waypoints=FakeWaypoints(SWEEP_WAYPOINTS),
        store=store,
        config=AppConfig(anchor_min_drop_m=0.05),
        motion=motion or FakeMotionManager(robot),
        is_task_busy=is_task_busy or (lambda: False),
        verticality_correction_provider=verticality_provider,
        on_change=on_change,
    )
    return service, robot, store


@pytest.mark.asyncio
async def test_start_validations(tmp_path):
    """start 守卫：点位未示教 400；任务进行中 409；会话进行中重复 start 409。"""
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(ToolCalibrationError, match="未示教"):
        await service.start(waypoint="nope")
    busy_service, _, _ = _make_service(tmp_path, is_task_busy=lambda: True)
    with pytest.raises(ToolCalibrationError, match="任务进行中") as exc_info:
        await busy_service.start(waypoint=TARGET_AREA_OBS)
    assert exc_info.value.status_code == 409
    await service.start(waypoint=TARGET_AREA_OBS)
    with pytest.raises(ToolCalibrationError, match="请先结束当前工具标定会话"):
        await service.start(waypoint=TARGET_AREA_OBS)


@pytest.mark.asyncio
async def test_start_anchor_guard_and_success(tmp_path):
    """anchor 旁路（issue #734 同口径）：臂停在观察位高度 → start 拒绝（防把相机
    高度当块顶）；贴到块顶 → start 记录 anchor 且不移动机器人，首步为 tip。"""
    service, robot, _store = _make_service(tmp_path)
    robot.pose = replace(robot.pose, z=SWEEP_OBS.z)  # 臂抬到观察位高度（z 校验必拒）
    with pytest.raises(ToolCalibrationError, match="观察位附近"):
        await service.start(waypoint=TARGET_AREA_OBS)
    robot.pose = ANCHOR_POSE
    result = await service.start(waypoint=TARGET_AREA_OBS)
    assert result["stage"] == "tip"
    assert result["active"] is True
    assert result["anchor"]["z"] == pytest.approx(ANCHOR_TOUCH)
    assert robot.moves == []  # start 不移动机器人
    assert result["sequence"][0]["id"] == "tip"
    assert result["sequence"][0]["state"] == "active"


@pytest.mark.asyncio
async def test_start_motion_failure_cleans_session(tmp_path):
    """运动建立失败对称清理（issue #758）：start_homography 已成功、start_placement
    抛错时，已置上的会话必须一并清掉——start 报 503 且不留悬挂会话，运动恢复后
    重试可正常开始。"""
    robot = FakeRobot(ANCHOR_POSE)
    motion = _FlakyMotionManager(robot)
    service, _, _ = _make_service(tmp_path, robot=robot, motion=motion)
    with pytest.raises(ToolCalibrationError, match="运动会话建立失败") as exc_info:
        await service.start(waypoint=TARGET_AREA_OBS)
    assert exc_info.value.status_code == 503
    assert service.session_view()["active"] is False
    motion.fail_placement = False
    result = await service.start(waypoint=TARGET_AREA_OBS)
    assert result["stage"] == "tip"


@pytest.mark.asyncio
async def test_tip_dual_touch_solves_and_publishes(tmp_path):
    """杯尖双触（issue #658 语义、#735 独立落盘）：两触位姿由已知偏心 w 合成 →
    解算恢复 w 并落盘发布（store + 指纹 + 失效链 on_change），生命周期进 COMPLETE。

    prepare 自动下降回 start 记录的 anchor 接触高度（末次移动 z = 接触高度）。"""
    changes: list[str] = []
    service, robot, store = _make_service(tmp_path, on_change=lambda: changes.append("fired"))
    await service.start(waypoint=TARGET_AREA_OBS)

    w_true = (0.004, 0.002)
    touches = synthesize_tip_touch_poses(w_true)
    for side in ("pos", "neg"):
        prepare = await service.prepare_step("tip", {"side": side})
        assert prepare["stage"] == "tip"  # prepare 不推进游标
        assert robot.moves[-1].z == pytest.approx(ANCHOR_TOUCH)  # 自动下降到接触高度
        robot.pose = touches[side]  # 人工贴合后的真实位姿（fake 直注）
        result = await service.confirm_step("tip", {"side": side})
    assert result["tip_eccentricity_xy"] == pytest.approx([4.0, 2.0], abs=1e-6)
    assert result["stage"] == "complete"  # 双触齐自动推进到终态
    assert result["calibrated"] is True
    assert result["stored_eccentricity_xy"] == pytest.approx([4.0, 2.0], abs=1e-6)
    assert result["measured_at"] is not None
    assert store.load() == pytest.approx(w_true, abs=1e-9)
    assert store.fingerprint() is not None
    assert changes == ["fired"]  # 失效链回调锁外恰好一次

    # 完成态收口：end 清会话，已落盘 w 不动
    final = await service.end()
    assert final["active"] is False
    assert final["stage"] == "idle"
    assert store.load() == pytest.approx(w_true, abs=1e-9)


@pytest.mark.asyncio
async def test_tip_prepare_applies_verticality_correction(tmp_path):
    """双触就位姿态与生产抓取同姿态族（ΔR 右乘，issue #658）：注入非单位 ΔR 时
    prepare 的移动目标 = 名义就位姿态经 apply_correction 校正后的位姿。"""
    rz = math.radians(3.0)
    correction = RigidCorrection(quaternion=rpy_to_quaternion(rz, 0.0, 0.0))
    service, robot, _store = _make_service(tmp_path, verticality_provider=lambda: correction)
    await service.start(waypoint=TARGET_AREA_OBS)
    await service.prepare_step("tip", {"side": "pos"})

    yaw = SWEEP_OBS.rz + math.pi / 4.0
    qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, yaw)
    nominal = RobotPose(x=ANCHOR_POSE.x, y=ANCHOR_POSE.y, z=ANCHOR_POSE.z + 0.05, qw=qw, qx=qx, qy=qy, qz=qz)
    expected = apply_correction(nominal, correction)
    moved = robot.moves[-2]  # 先抬余量旋转（校正后），末次为直降接触高度
    assert (moved.x, moved.y, moved.z) == pytest.approx((expected.x, expected.y, expected.z), abs=1e-9)
    assert moved.quaternion == pytest.approx(expected.quaternion, abs=1e-9)
    assert robot.moves[-1].z == pytest.approx(ANCHOR_TOUCH)
    assert robot.moves[-1].quaternion == pytest.approx(expected.quaternion, abs=1e-9)


@pytest.mark.asyncio
async def test_tip_confirm_z_window_guard(tmp_path):
    """双触确认 z 窗口：偏离块顶接触高度即确认 → 显式报错（自动下降后卫守仍拦
    「人工点动修偏了」的场景）。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS)
    await service.prepare_step("tip", {"side": "pos"})
    # 自动下降后 z = anchor 接触高度；模拟人工修偏（抬离 20mm）再确认 → 拒收
    robot.pose = replace(robot.pose, z=ANCHOR_TOUCH + 0.02)
    with pytest.raises(ToolCalibrationError, match="未触到标定块顶面"):
        await service.confirm_step("tip", {"side": "pos"})
    assert service.session_view()["tip_touches"] == []  # 拒收不记账


@pytest.mark.asyncio
async def test_tip_solve_guard_rejects_and_clears(tmp_path):
    """双触守卫拒收（两触 z 不一致 = 未触同一点）：报错并清空触摸记录，可重触；
    重触合格后正常解算发布。"""
    changes: list[str] = []
    service, robot, store = _make_service(tmp_path, on_change=lambda: changes.append("fired"))
    await service.start(waypoint=TARGET_AREA_OBS)
    w_true = (0.004, 0.002)
    touches = synthesize_tip_touch_poses(w_true)
    # 第一触合格；第二触 z 偏 5mm（未触同一点）→ 解算守卫拒收
    robot.pose = touches["pos"]
    await service.confirm_step("tip", {"side": "pos"})
    robot.pose = replace(touches["neg"], z=ANCHOR_TOUCH - 0.005)
    with pytest.raises(ToolCalibrationError, match="解算拒收"):
        await service.confirm_step("tip", {"side": "neg"})
    assert service.session_view()["tip_touches"] == []  # 已清空待重触
    assert store.load() is None
    assert changes == []  # 拒收不发布、不触发失效链
    # 重触：两触合格 → 正常解算发布
    robot.pose = touches["pos"]
    await service.confirm_step("tip", {"side": "pos"})
    robot.pose = touches["neg"]
    result = await service.confirm_step("tip", {"side": "neg"})
    assert result["stage"] == "complete"
    assert store.load() == pytest.approx(w_true, abs=1e-9)
    assert changes == ["fired"]


@pytest.mark.asyncio
async def test_tip_skip_publishes_none(tmp_path):
    """跳过双触：显式发布 w=None（置零缺省回退）——文件落盘、指纹置零态、
    失效链触发，与「从未测量」（无文件、指纹键缺省）可区分。"""
    changes: list[str] = []
    service, _robot, store = _make_service(tmp_path, on_change=lambda: changes.append("fired"))
    await service.start(waypoint=TARGET_AREA_OBS)
    result = await service.skip_step("tip")
    assert result["stage"] == "complete"
    assert result["calibrated"] is False
    assert result["stored_eccentricity_xy"] is None
    assert result["measured_at"] is not None  # 显式置零发布已落盘
    assert store.load() is None
    assert store.fingerprint() is not None  # 置零态有自己的指纹（区别于未测量）
    assert changes == ["fired"]


@pytest.mark.asyncio
async def test_sequence_cursor_guards(tmp_path):
    """游标守卫（issue #672）：序列外步骤 id 一律拒绝（tool 单步序列，tip 以外
    均为未知步骤）；会话未开始操作序列报 409；side 参数校验。"""
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(ToolCalibrationError, match="当前不在工具标定会话中") as exc_info:
        await service.confirm_step("tip", {"side": "pos"})
    assert exc_info.value.status_code == 409
    await service.start(waypoint=TARGET_AREA_OBS)
    with pytest.raises(ToolCalibrationError, match="未知步骤"):
        await service.confirm_step("locate")
    with pytest.raises(ToolCalibrationError, match="未知步骤"):
        await service.skip_step("locate")
    with pytest.raises(ToolCalibrationError, match="未知步骤"):
        await service.prepare_step("locate")
    with pytest.raises(ToolCalibrationError, match="side 必须为"):
        await service.confirm_step("tip", {"side": "up"})


@pytest.mark.asyncio
async def test_jog_allowed_in_tip_translation_only(tmp_path):
    """会话内 jog（issue #668 语义由 tool 继承）：仅 tip 步放行、仅平移；运动走
    PlacementMotion.jog_translation，z 向下降即触摸就位修正；返回当前位姿供前端回显。"""
    service, robot, _store = _make_service(tmp_path)
    await service.start(waypoint=TARGET_AREA_OBS)
    z0 = robot.pose.z
    res = await service.jog(axis="z", direction=-1, translation_step_mm=2.0)
    assert robot.pose.z == pytest.approx(z0 - 0.002)
    assert res["stage"] == "tip"
    assert res["pose"]["z"] == pytest.approx(z0 - 0.002)
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=5.0)
    assert robot.pose.x == pytest.approx(x0 + 0.005)


@pytest.mark.asyncio
async def test_jog_rejected_without_session_and_validation(tmp_path):
    """会话内 jog：无会话 409；axis/direction/步长参数校验（步长为表首尾闭区间，
    超上限拒绝——贴近工件触摸时大步长危险）；完成后（非 tip 游标态）拒绝。"""
    service, robot, _store = _make_service(tmp_path)
    with pytest.raises(ToolCalibrationError, match="当前不在工具标定会话中"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)
    await service.start(waypoint=TARGET_AREA_OBS)
    with pytest.raises(ToolCalibrationError, match="axis 必须为 x/y/z"):
        await service.jog(axis="roll", direction=1, translation_step_mm=1.0)
    with pytest.raises(ToolCalibrationError, match="direction"):
        await service.jog(axis="x", direction=2, translation_step_mm=1.0)
    with pytest.raises(ToolCalibrationError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=0.3)
    with pytest.raises(ToolCalibrationError, match="无效的平移步长"):
        await service.jog(axis="x", direction=1, translation_step_mm=10.5)
    # 范围内非表内值（统一面板滑块自由整数值）放行
    x0 = robot.pose.x
    await service.jog(axis="x", direction=1, translation_step_mm=7.0)
    assert robot.pose.x == pytest.approx(x0 + 0.007)
    # 发布后进 COMPLETE：游标态不再是 tip，点动拒绝
    await service.skip_step("tip")
    with pytest.raises(ToolCalibrationError, match="当前不在工具标定会话中"):
        await service.jog(axis="z", direction=-1, translation_step_mm=1.0)


@pytest.mark.asyncio
async def test_cancel_discards_session_without_publish(tmp_path):
    """cancel 丢弃会话：未发布任何测量（已落盘的 w 不动），失效链不触发。"""
    changes: list[str] = []
    service, _robot, store = _make_service(tmp_path, on_change=lambda: changes.append("fired"))
    await service.start(waypoint=TARGET_AREA_OBS)
    result = await service.cancel()
    assert result["active"] is False
    assert result["stage"] == "idle"
    assert store.load() is None
    assert store.fingerprint() is None  # 未测量 = 指纹键缺省
    assert changes == []


@pytest.mark.asyncio
async def test_delete_stored_eccentricity(tmp_path):
    """删除已落盘偏心：二次确认 + 会话空闲守卫；删除后指纹键缺省化并触发失效链。"""
    changes: list[str] = []
    service, robot, store = _make_service(tmp_path, on_change=lambda: changes.append("fired"))
    await service.start(waypoint=TARGET_AREA_OBS)
    # 会话进行中删除拒绝
    with pytest.raises(ToolCalibrationError, match="会话进行中"):
        await service.delete_stored_eccentricity(confirmed=True)
    touches = synthesize_tip_touch_poses((0.004, 0.002))
    for side in ("pos", "neg"):
        robot.pose = touches[side]
        await service.confirm_step("tip", {"side": side})
    await service.end()
    assert store.load() is not None
    # 未二次确认拒绝
    with pytest.raises(ToolCalibrationError, match="二次确认"):
        await service.delete_stored_eccentricity(confirmed=False)
    assert store.load() is not None
    result = await service.delete_stored_eccentricity(confirmed=True)
    assert result["calibrated"] is False
    assert store.load() is None
    assert store.fingerprint() is None
    assert changes == ["fired", "fired"]  # 发布一次 + 删除一次


@pytest.mark.asyncio
async def test_end_requires_complete(tmp_path):
    """end 仅完成态可调：会话进行中 / 空闲态一律 409。"""
    service, _robot, _store = _make_service(tmp_path)
    with pytest.raises(ToolCalibrationError, match="不在完成态"):
        await service.end()
    await service.start(waypoint=TARGET_AREA_OBS)
    with pytest.raises(ToolCalibrationError, match="不在完成态"):
        await service.end()


def test_store_fingerprint_tracks_value_changes(tmp_path):
    """失效链第三键语义（issue #735）：未测量无指纹；测量/重测/置零/删除各变一次
    ——指纹只覆盖 w 值本身（与 measured_at 无关），相机模型重标不再连带作废 w。"""
    store = ToolCalibrationStore(calibration_root=tmp_path / "calibration")
    assert store.fingerprint() is None  # 未测量 = 指纹键缺省
    store.save((0.004, 0.002))
    fp_a = store.fingerprint()
    assert fp_a is not None
    store.save((0.004, 0.002))  # 同值重测：指纹不变（内容寻址）
    assert store.fingerprint() == fp_a
    store.save((0.001, -0.003))  # 重测变化 → 指纹变
    fp_b = store.fingerprint()
    assert fp_b is not None and fp_b != fp_a
    store.save(None)  # 置零发布 → 指纹再变且非 None（区别于未测量）
    fp_zero = store.fingerprint()
    assert fp_zero is not None and fp_zero != fp_b
    store.delete()  # 删除 → 回到键缺省
    assert store.fingerprint() is None


@pytest.mark.asyncio
async def test_third_fingerprint_key_drives_compensation_invalidation(tmp_path):
    """失效链第三键闭环（issue #735 spec #8）：``cup_eccentricity`` 键仅在已测量时
    并入 ``resolve_calibration_fingerprints``；w 重测 → 仅第三键失配 → 补偿经验按
    #659 语义作废清零重绑（旧学习值不复活，首样本全量建基准）。"""
    from camera_model_testkit import publish_synthetic_model

    from embodied_agent.calibration.compensation.experience import CompensationExperience
    from embodied_agent.calibration.compensation.store import PlacementCompensationStore
    from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints
    from embodied_agent.camera.store import CameraModelStore
    from robot_protocol.compensation_math import ToolPushCorrection

    camera_store = CameraModelStore(tmp_path / "camera_model.json")
    publish_synthetic_model(camera_store)
    tool_store = ToolCalibrationStore(calibration_root=tmp_path / "calibration")
    experience = CompensationExperience(PlacementCompensationStore(calibration_root=tmp_path / "comp"))

    def _fingerprints() -> dict[str, str]:
        return resolve_calibration_fingerprints(camera_store, cup_eccentricity_fingerprint=tool_store.fingerprint())

    # 未测量：键缺省（存量样本/经验不受影响）
    assert "cup_eccentricity" not in _fingerprints()

    # 测量 w 后第三键并入；经验绑定含键指纹并累积两笔（均值生效中）
    tool_store.save((0.004, 0.002))
    fp1 = _fingerprints()
    assert fp1["cup_eccentricity"] == tool_store.fingerprint()
    for yaw in (-0.8, -0.6):
        accepted, state = await experience.record_observation(
            yaw_sample_deg=yaw, fingerprints=fp1, tool_push_increment=ToolPushCorrection(-0.002, 0.001)
        )
        assert accepted is True
    assert state.estimator.sample_count == 2

    # w 重测 → 仅第三键变化（其余键逐位一致）→ 失配作废旧账、清零重绑
    tool_store.save((0.001, -0.003))
    fp2 = _fingerprints()
    assert fp2["cup_eccentricity"] != fp1["cup_eccentricity"]
    others = {k: v for k, v in fp1.items() if k != "cup_eccentricity"}
    assert {k: v for k, v in fp2.items() if k != "cup_eccentricity"} == others
    accepted, state = await experience.record_observation(
        yaw_sample_deg=0.4, fingerprints=fp2, tool_push_increment=ToolPushCorrection(0.001, 0.0)
    )
    assert accepted is True
    assert state.layer_fingerprints == fp2
    assert state.estimator.sample_count == 1  # 旧两笔均值不复活
    assert state.estimator.yaw_deg == pytest.approx(0.4)
