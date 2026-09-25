# SPDX-License-Identifier: Apache-2.0
"""SelfCheckStep 斜角自检会话集成（issue #1863）：L1 会话序列测试。

替身纪律（tests/AGENTS.md）：CarriedBlockRobot/FakeDetection 只伪造 I/O 与
携带块物理世界（块被吸住后随法兰刚体旋转——物理事实输入，oracle），位姿合成
走 robot_protocol 原语，反解数学（solve_world_offset）不复刻。锚定偏移场景 =
锚定起始位姿偏移 e（模型世界系 = 锚定触摸法兰读数系，视觉 oracle 恒见真值），
与生产误差链同构。数学回归（L0 六步数据）在 test_homography_selfcheck.py。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_BLOCK_XY,
    SWEEP_OBS,
    CarriedBlockRobot,
    FakeDetection,
    FakeLogger,
    FakeRobot,
    _make_service,
    _run_locate,
    _run_to_review,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.homography.sweep import HomographySessionError  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

# 现场实证量级的锚定偏移（issue #1863 证据包：锚定记录 (−3.06, +0.69)mm）
E_TRUE_MM = (-3.06, 0.69)


def _biased_anchor_robot(e_mm: tuple[float, float]) -> CarriedBlockRobot:
    """锚定位姿偏移 e 的携带块世界：操作工触摸块顶偏心 e（真值块心仍在 SWEEP_BLOCK_XY），
    锚定记录 = 块真心 + e → 模型世界系整体带 e（生产误差链同构）。"""
    return CarriedBlockRobot(
        RobotPose(
            SWEEP_BLOCK_XY[0] + e_mm[0] / 1000.0,
            SWEEP_BLOCK_XY[1] + e_mm[1] / 1000.0,
            SWEEP_ANCHOR_POSE.z,
            *SWEEP_ANCHOR_POSE.quaternion,
        )
    )


async def _run_to_selfcheck(service) -> None:
    """start → locate → 逐点扫完，停在 selfcheck（自检 confirm 由测试各自驱动）。"""
    start = await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await _run_locate(service)
    for _ in range(start["total_points"]):
        result = await service.confirm_step("sweep")
        if result["phase"] == "selfcheck":
            return
    raise AssertionError("sweep 未推进到 selfcheck")


@pytest.mark.asyncio
async def test_selfcheck_solves_and_corrects_anchor_offset(tmp_path):
    """e≈3mm 场景：自检解出 e、自动校正候选模型、复检残差≈0、通过并随发布落
    world_offset——免真值标定（两次测量同模型同姿态，e 在差分中相消）。"""
    robot = _biased_anchor_robot(E_TRUE_MM)
    service, _robot, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    selfcheck = await _run_to_review(service)
    assert selfcheck["passed"] is True
    assert selfcheck["corrected"] is True
    assert selfcheck["pre_rotated"] is True  # 默认场景几何：θ=0 对 β≈177.6° 杠杆不足，预旋抬杠杆
    assert selfcheck["lever"] >= 0.3
    solved_e = selfcheck["solved_e_mm"]
    assert math.hypot(solved_e[0] - E_TRUE_MM[0], solved_e[1] - E_TRUE_MM[1]) <= 0.5, solved_e
    assert math.hypot(*selfcheck["residual_mm"]) <= 0.5  # 校正后二次 r≈0（passed 的直接证据）
    # 会话存档序列化带出（前端切页恢复）
    view = service.session_view()
    assert view["selfcheck"]["state"] == "passed"
    # 发布：候选模型携带 world_offset ≈ e
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    offset = finish["world_offset_mm"]
    assert math.hypot(offset[0] - E_TRUE_MM[0], offset[1] - E_TRUE_MM[1]) <= 0.5
    stored = store.load()
    assert stored is not None
    assert (
        math.hypot(stored.model.world_offset_mm[0] - E_TRUE_MM[0], stored.model.world_offset_mm[1] - E_TRUE_MM[1])
        <= 0.5
    )


@pytest.mark.asyncio
async def test_selfcheck_zero_offset_passes_without_correction(tmp_path):
    """e=0 场景（锚定恰好对心）：解出 |e|≤阈不校正，直接通过；发布模型零偏移
    （world_offset_mm 缺省 (0,0)，盘上不落键——旧格式字节级兼容）。"""
    service, _robot, store = _make_service(tmp_path)
    selfcheck = await _run_to_review(service)
    assert selfcheck["passed"] is True
    assert math.hypot(*selfcheck["solved_e_mm"]) <= 0.5
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    assert math.hypot(*finish["world_offset_mm"]) <= 0.5
    stored = store.load()
    assert stored is not None
    assert "world_offset_mm" not in stored.model.to_dict()  # 零偏移不落键
    assert math.hypot(*stored.model.world_offset_mm) <= 0.5


@pytest.mark.asyncio
async def test_selfcheck_blocked_residual_blocks_publish(tmp_path):
    """不通过路径：放置残差不服从常量偏移模型（交替滑移 ±1.5mm，两次测量反向）
    → 校正后残差仍超阈 → done=True 进 review 展示结果，但 finish 拒绝发布
    （锚定/模型存在系统偏移，不带病入库），store 不落任何模型。"""
    slip_mm = 1.5

    class _SlippingBlockRobot(CarriedBlockRobot):
        """每次 release 附加交替方向滑移（确定性物理异常：块放置打滑）。"""

        def __init__(self, pose):
            super().__init__(pose)
            self._slip_sign = 1.0

        async def release(self) -> bool:
            await super().release()
            self.block_xy[0] += self._slip_sign * slip_mm / 1000.0
            self._slip_sign = -self._slip_sign
            return True

    robot = _SlippingBlockRobot(
        RobotPose(SWEEP_ANCHOR_POSE.x, SWEEP_ANCHOR_POSE.y, SWEEP_ANCHOR_POSE.z, *SWEEP_ANCHOR_POSE.quaternion)
    )
    service, _robot, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    await _run_to_selfcheck(service)
    selfcheck = await service.confirm_step("selfcheck")
    assert selfcheck["done"] is True
    assert selfcheck["passed"] is False
    assert selfcheck["state"] == "blocked"
    assert math.hypot(*selfcheck["residual_mm"]) > 0.5
    assert service.session_view()["phase"] == "review"  # 进 review 展示，但闸在 finish
    with pytest.raises(HomographySessionError, match="存在系统偏移"):
        await service.confirm_step("review")
    assert store.load() is None  # 不带病入库
    assert service.session_view()["active"] is True  # 会话保留（复核/取消入口不丢）


@pytest.mark.asyncio
async def test_selfcheck_blocked_force_publishes_with_warning(tmp_path):
    """强制发布通道（2026-09-25 现场裁决）：自检未通过时 finish 默认仍拒发（报错
    文案指引 force）；带 ``{"force": true}` 则发布——warnings 与 camera_model_finish_forced
    日志留痕，模型照常落库（操作者最终裁决权，不带病入库不再是硬闸）。"""
    slip_mm = 1.5

    class _SlippingBlockRobot(CarriedBlockRobot):
        """每次 release 附加交替方向滑移（同 blocked 场景，确定性物理异常）。"""

        def __init__(self, pose):
            super().__init__(pose)
            self._slip_sign = 1.0

        async def release(self) -> bool:
            await super().release()
            self.block_xy[0] += self._slip_sign * slip_mm / 1000.0
            self._slip_sign = -self._slip_sign
            return True

    robot = _SlippingBlockRobot(
        RobotPose(SWEEP_ANCHOR_POSE.x, SWEEP_ANCHOR_POSE.y, SWEEP_ANCHOR_POSE.z, *SWEEP_ANCHOR_POSE.quaternion)
    )
    logger = FakeLogger()
    service, _robot, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot), logger=logger)
    await _run_to_selfcheck(service)
    selfcheck = await service.confirm_step("selfcheck")
    assert selfcheck["passed"] is False
    # 默认拒发且文案指引 force 通道
    with pytest.raises(HomographySessionError, match="force=true 强制发布"):
        await service.confirm_step("review")
    # force 发布：成功落库 + 警告/日志留痕
    finish = await service.confirm_step("review", {"force": True})
    assert finish["published"] is True
    assert any("强制发布" in w for w in finish["warnings"])
    forced_logs = [message for action, message in logger.entries if action == "camera_model_finish_forced"]
    assert forced_logs and "操作者强制发布" in forced_logs[0]
    assert store.load() is not None  # 模型已落库
    assert service.session_view()["active"] is False  # 发布后会话清（终态）


@pytest.mark.asyncio
async def test_selfcheck_pre_rotate_insufficient_lever_raises(tmp_path):
    """预旋后杠杆仍不足：普通 FakeRobot 无携带块物理（预旋后 θ 不变，检测恒报 0°）
    → 预旋一次仍 |β−α|≈2.4° → 显式报错阻断（e 不可观测，不猜），会话停在 selfcheck。

    issue #1863 实操验证：标准标定布局的标定块在托盘槽内，仿真按任务规则不可吸附
    （GRIP 回 OK 但不持有）→ 块角不变 → 杠杆仍不足——文案须点破吸附/槽位原因与移位建议。"""
    robot = FakeRobot(SWEEP_ANCHOR_POSE)
    service, _robot, _store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    await _run_to_selfcheck(service)
    with pytest.raises(HomographySessionError) as exc_info:
        await service.confirm_step("selfcheck")
    message = str(exc_info.value)
    assert "杠杆不足" in message
    assert "槽位" in message  # 点破槽内摆放不可吸附的原因与移位建议（实操验证缺口）
    assert service.session_view()["phase"] == "selfcheck"


# ─── 角度跟随守卫（issue #1863 实操验证缺口：吸附失效不得假通过）───


class _DeadGripRobot(CarriedBlockRobot):
    """吸附失效替身：GRIP 回 OK 但不持有（与仿真对 IN_SLOT 槽内块的 _evaluate_suction
    语义同构）——块纹丝不动，r=(0,0) 若无守卫会解出 e=(0,0) 假通过。"""

    async def grip(self):
        self.grips += 1  # 计数保留；不记录持有偏移 → release 不改变块状态
        return True


class _GripOnceThenDeadRobot(CarriedBlockRobot):
    """首次吸附有效（预旋角度跟随通过），其后空吸——测量 pass 角度守卫应拦截。"""

    def __init__(self, pose):
        super().__init__(pose)
        self._holds_left = 1

    async def grip(self):
        if self._holds_left > 0:
            self._holds_left -= 1
            return await super().grip()
        self.grips += 1
        return True


@pytest.mark.asyncio
async def test_selfcheck_pre_rotate_dead_grip_reports_suction_failure(tmp_path):
    """预旋角度跟随守卫：块初始角取 |β−α|≈18.5°（杠杆 0.32 落在 [0.30,0.35)——
    预旋触发但空吸后杠杆不变、仍过杠杆下限），空吸 → 块角不随 ±40° 转动 →
    报「吸附未生效」（含槽位原因与移位建议），不进测量/校正分支。"""
    beta_deg = math.degrees(SWEEP_OBS.rz)  # locate 保持观察位姿态，β = 归中观察位 rz
    robot = _DeadGripRobot(SWEEP_ANCHOR_POSE, block_angle_deg=beta_deg - 18.5)
    service, _robot, _store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    await _run_to_selfcheck(service)
    with pytest.raises(HomographySessionError) as exc_info:
        await service.confirm_step("selfcheck")
    message = str(exc_info.value)
    assert "吸附未生效" in message
    assert "槽位" in message
    assert service.session_view()["phase"] == "selfcheck"  # 守卫拦截，不进测量/通过分支
    assert service.session_view()["selfcheck"] is None


@pytest.mark.asyncio
async def test_selfcheck_measurement_dead_grip_reports_suction_failure(tmp_path):
    """测量角度跟随守卫：预旋正常跟随（转过 40°），测量空吸 → 块角停在 40° 未随
    (β−α) 转动 → 报「吸附未生效」，不进反解/校正分支（假通过缺口封堵）。"""
    robot = _GripOnceThenDeadRobot(SWEEP_ANCHOR_POSE)
    service, _robot, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    await _run_to_selfcheck(service)
    with pytest.raises(HomographySessionError) as exc_info:
        await service.confirm_step("selfcheck")
    message = str(exc_info.value)
    assert "吸附未生效" in message
    assert "测量" in message  # 守卫定位在测量 pass（预旋已跟随通过）
    assert service.session_view()["phase"] == "selfcheck"
    assert service.session_view()["selfcheck"] is None
    assert store.load() is None  # 未发布任何模型


@pytest.mark.asyncio
async def test_review_rescan_transfers_world_offset_to_resolved_model(tmp_path):
    """自检后 review 重扫：候选缓存失效 → finish 重解结构并把自检测得的世界偏移
    转移到重解模型（e 修正锚定世界原点，与扫点点对质量正交）——重扫不会静默
    丢掉自检校正。"""
    robot = _biased_anchor_robot(E_TRUE_MM)
    service, _robot, store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot))
    await _run_to_review(service)
    resweep = await service.confirm_step("review", {"index": 4})
    assert resweep["status"] == "confirmed"
    finish = await service.confirm_step("review")
    assert finish["published"] is True
    offset = finish["world_offset_mm"]
    assert math.hypot(offset[0] - E_TRUE_MM[0], offset[1] - E_TRUE_MM[1]) <= 0.5
    stored = store.load()
    assert stored is not None
    assert (
        math.hypot(stored.model.world_offset_mm[0] - E_TRUE_MM[0], stored.model.world_offset_mm[1] - E_TRUE_MM[1])
        <= 0.5
    )


@pytest.mark.asyncio
async def test_selfcheck_skippable_leaves_trace(tmp_path):
    """自检可跳过（967ae2c6 操作者裁决快速迭代通道）：skip 成功 + 留痕日志 +
    阶段推进到 review（未消偏模型仍可发布——e×旋转误差由业务侧暴露，#1939）。"""
    robot = CarriedBlockRobot(
        RobotPose(SWEEP_ANCHOR_POSE.x, SWEEP_ANCHOR_POSE.y, SWEEP_ANCHOR_POSE.z, *SWEEP_ANCHOR_POSE.quaternion)
    )
    logger = FakeLogger()
    service, _robot, _store = _make_service(tmp_path, robot=robot, detection=FakeDetection(robot), logger=logger)
    await _run_to_selfcheck(service)
    result = await service.skip_step("selfcheck")
    assert result.get("skipped") is True
    assert service.session_view()["phase"] == "review"
    skipped_logs = [message for action, message in logger.entries if action == "camera_model_selfcheck_skipped"]
    assert skipped_logs
