# SPDX-License-Identifier: Apache-2.0
"""RobotService 抓取/放置序列测试（mock client，验证命令编排顺序与位姿合成）。"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.robot.placement.composition import PlacementCorrectionStack
from embodied_agent.robot.placement.math import CarriedOrientation, PickTarget
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from robot_protocol.compensation_math import RigidCorrection, ToolPushCorrection, apply_world_compensation
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rpy_to_quaternion
from robot_protocol.speed import PickPlaceSpeeds, SpeedGear
from robot_protocol.waypoint_names import SCENE_OBS

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from testkit_data import HOME  # noqa: E402


@pytest.fixture()
def config():
    """不加载 .env 的干净配置（OS 同名环境变量由 tests/conftest.py 全局清除）。"""
    return AppConfig(_env_file=None)


@pytest.fixture()
def waypoints(tmp_path):
    """使用临时目录的点位管理器。"""
    return WaypointManager(file_path=str(tmp_path / "waypoints.json"))


@pytest.fixture()
def mock_client():
    """记录所有调用的 mock 客户端，命令方法默认返回 True。"""
    client = AsyncMock()
    client.is_connected = True
    # 所有原子命令返回 True（模拟成功）
    client.movej.return_value = True
    client.movel.return_value = True
    client.move_rel.return_value = True
    client.rotate_rel.return_value = True
    client.get_pose.return_value = RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0)
    client.descend.return_value = True
    client.ascend.return_value = True
    client.grip.return_value = True
    client.release.return_value = True
    return client


@pytest.fixture()
def service(mock_client, waypoints, config):
    return RobotService(client=mock_client, waypoints=waypoints, config=config)


def _target(x=0.3, y=-0.1, z=0.05, angle_deg=0.0):
    """绝对坐标目标 + 单位姿态拍照位（默认 offset 为 0 → 合成位姿即恒等姿态）。"""
    return PickTarget(x=x, y=y, z=z, angle_deg=angle_deg, capture_pose=RobotPose())


def _bind_stack(service, **corrections) -> None:
    service.set_placement_correction_stack_provider(lambda _tray_key: PlacementCorrectionStack(**corrections))


@pytest.mark.asyncio
async def test_close_delegates_to_terminal_client_close(service, mock_client):
    """运行时关闭必须使用终止型 close，禁止后续惰性重连。"""
    await service.close()

    mock_client.close.assert_awaited_once_with()


class TestPickAt:
    """pick_at 命令序列：movel(悬停) → descend → grip → ascend（issue #125 后接近段走直线）。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client):
        """验证 pick_at 按正确顺序调用 movel → descend → grip → ascend。"""
        result = await service.pick_at(_target())

        assert result is True
        assert mock_client.movel.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.grip.await_count == 1
        assert mock_client.ascend.await_count == 1

        # 验证调用顺序（就近对正参照当前实测法兰 rz，issue #268/#658：首位读位姿）
        calls = mock_client.method_calls
        assert calls[0][0] == "get_pose"
        assert calls[1][0] == "movel"
        assert calls[2][0] == "descend"
        assert calls[3][0] == "grip"
        assert calls[4][0] == "ascend"

    @pytest.mark.asyncio
    async def test_hover_above_work_z(self, service, mock_client, config):
        """悬停 z = 目标工作高度 + hover_clearance（anchor_z 相对语义，issue #125 撞机修复）。"""
        await service.pick_at(_target(x=0.3, y=-0.1, z=0.02))

        hover_pose: RobotPose = mock_client.movel.call_args[0][0]
        assert hover_pose.z == pytest.approx(0.02 + config.hover_clearance)
        assert hover_pose.z != pytest.approx(0.02)  # 不是目标的 z
        assert hover_pose.x == pytest.approx(0.3)
        assert hover_pose.y == pytest.approx(-0.1)
        assert hover_pose.qw == pytest.approx(1.0)  # 单位姿态（angle=0、拍照位恒等、offset=0）

    @pytest.mark.asyncio
    async def test_descend_ascend_distance(self, service, mock_client, config):
        """下降和抬升只覆盖 hover_clearance，不再越过轻触法兰位下压。"""
        await service.pick_at(_target(x=0.2, y=0.1))

        expected = config.hover_clearance
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), SpeedGear.MEDIUM)
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), SpeedGear.MEDIUM)

    @pytest.mark.asyncio
    async def test_forwards_three_speed_gears(self, service, mock_client, config):
        await service.pick_at(
            _target(),
            PickPlaceSpeeds(hover="FAST", descend="VERY_SLOW", ascend="SLOW"),
        )

        expected = config.hover_clearance
        hover_pose = mock_client.movel.call_args.args[0]
        mock_client.movel.assert_awaited_once_with(hover_pose, "FAST")
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), "VERY_SLOW")
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), "SLOW")

    @pytest.mark.asyncio
    async def test_invalid_later_stage_speed_rejected_before_any_motion(self, service, mock_client):
        with pytest.raises(ValueError, match="速度挡位"):
            await service.pick_at(_target(), PickPlaceSpeeds(descend="turbo"))

        mock_client.movel.assert_not_awaited()
        mock_client.descend.assert_not_awaited()
        mock_client.grip.assert_not_awaited()


class TestPlaceAt:
    """place_at 命令序列：movel(悬停) → descend → release → ascend。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client):
        """验证 place_at 按正确顺序调用 movel → descend → release → ascend。"""
        result = await service.place_at(_target(x=0.4, y=0.2, z=0.06))

        assert result is True
        assert mock_client.movel.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.release.await_count == 1
        assert mock_client.ascend.await_count == 1

        calls = mock_client.method_calls
        assert calls[0][0] == "movel"
        assert calls[1][0] == "descend"
        assert calls[2][0] == "release"
        assert calls[3][0] == "ascend"

    @pytest.mark.asyncio
    async def test_hover_above_work_z(self, service, mock_client, config):
        """悬停 z = 目标工作高度 + hover_clearance（同 pick_at 的 anchor_z 相对语义）。"""
        await service.place_at(_target(x=0.4, y=0.2, z=0.03))

        hover_pose: RobotPose = mock_client.movel.call_args[0][0]
        assert hover_pose.z == pytest.approx(0.03 + config.hover_clearance)
        assert hover_pose.z != pytest.approx(0.03)
        assert hover_pose.x == pytest.approx(0.4)
        assert hover_pose.y == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_place_uses_release_not_grip(self, service, mock_client):
        """place_at 调用 release 而非 grip。"""
        await service.place_at(_target(x=0.4, y=0.2))

        mock_client.release.assert_awaited_once()
        mock_client.grip.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_defaults_each_stage_to_medium(self, service, mock_client, config):
        await service.place_at(_target())

        expected = config.hover_clearance
        hover_pose = mock_client.movel.call_args.args[0]
        mock_client.movel.assert_awaited_once_with(hover_pose, SpeedGear.MEDIUM)
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), SpeedGear.MEDIUM)
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), SpeedGear.MEDIUM)

    @pytest.mark.asyncio
    async def test_forwards_three_speed_gears(self, service, mock_client, config):
        """place_at 同 pick_at：三挡分别传到 movel 悬停、下降、抬升段（规格验收项 8）。"""
        await service.place_at(
            _target(),
            PickPlaceSpeeds(hover="FAST", descend="VERY_SLOW", ascend="SLOW"),
        )

        expected = config.hover_clearance
        hover_pose = mock_client.movel.call_args.args[0]
        mock_client.movel.assert_awaited_once_with(hover_pose, "FAST")
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), "VERY_SLOW")
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), "SLOW")

    @pytest.mark.asyncio
    async def test_invalid_later_stage_speed_rejected_before_any_motion(self, service, mock_client):
        with pytest.raises(ValueError, match="速度挡位"):
            await service.place_at(_target(), PickPlaceSpeeds(ascend="turbo"))

        mock_client.movel.assert_not_awaited()
        mock_client.descend.assert_not_awaited()
        mock_client.release.assert_not_awaited()


class TestMotionSpeedGear:
    @pytest.mark.asyncio
    async def test_move_to_forwards_speed_gear(self, service, mock_client):
        pose = RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0)

        await service.move_to(pose, SpeedGear.FAST)

        mock_client.movej.assert_awaited_once_with(pose, SpeedGear.FAST)


class TestPoseComposition:
    """位姿合成：绝对坐标 + 角度/拍照位姿态 → 完整运动位姿。"""

    def test_pick_xy_from_absolute(self, service):
        """吸取位姿 xy 直接取绝对坐标（不再二次变换）。"""
        pose = service.compute_pick_target(_target(x=0.35, y=-0.15, z=0.05))
        assert pose.x == pytest.approx(0.35)
        assert pose.y == pytest.approx(-0.15)

    def test_pick_does_not_use_place_height_offset(self, service):
        """放置侧的高度偏移不反向作用于抓取（ADR 0013）。"""
        _bind_stack(service, place_height_offset_m=0.01)
        pose = service.compute_pick_target(_target(z=0.05))
        assert pose.z == pytest.approx(0.05)

    def test_pick_rz_defaults_to_canonical_angle(self, service):
        """不传当前法兰 rz 时抓取 rz = 规范角（测试/工具显式调用路径）。"""
        capture = RobotPose(qw=1.0)  # 单位姿态 rz=0
        target = PickTarget(x=0.3, y=-0.1, z=0.05, angle_deg=20.0, capture_pose=capture)
        assert math.degrees(service.compute_pick_target(target).rz) == pytest.approx(20.0)


class TestPickNearestAlignment:
    """抓取就近对正（issue #268；#658 恢复，回退 #648 锁 rz）：{θ, θ±90°} 中选离当前
    法兰 rz 最近者，旋转恒 ≤45°。

    物理等价依据：正方形块 90° 对称 + 放置 rz 固定 → 落点与偏置世界方向与选择无关。
    """

    def test_chooses_minus_90_equivalent_when_closer(self, service):
        """从放置位（rz≈-89°）去抓 θ=20° 的块：-70° 比 20° 近（19° vs 109°）。"""
        pose = service.compute_pick_target(_target(angle_deg=20.0), current_rz_rad=math.radians(-89.0))
        assert math.degrees(pose.rz) == pytest.approx(-70.0)

    def test_rotation_never_exceeds_45_deg(self, service):
        for angle in range(-45, 45, 3):
            for current in range(-180, 180, 7):
                pose = service.compute_pick_target(
                    _target(angle_deg=float(angle)), current_rz_rad=math.radians(float(current))
                )
                diff = (math.degrees(pose.rz) - current + 180.0) % 360.0 - 180.0
                assert abs(diff) <= 45.0 + 1e-9

    def test_tie_prefers_canonical_angle(self, service):
        """等距时保持规范角（不引入无谓旋转）。"""
        pose = service.compute_pick_target(_target(angle_deg=0.0), current_rz_rad=math.radians(45.0))
        assert math.degrees(pose.rz) == pytest.approx(0.0)

    def test_wraps_across_180_boundary(self, service):
        # θ=-40° 的四候选 {-40, -130, 50, 140}：ref=179° 最近的是 140°（环绕差 39°）
        pose = service.compute_pick_target(_target(angle_deg=-40.0), current_rz_rad=math.radians(179.0))
        assert math.degrees(pose.rz) == pytest.approx(140.0)

    @pytest.mark.asyncio
    async def test_pick_at_uses_current_pose_for_nearest_alignment(self, service, mock_client):
        """pick_at 以当前实测位姿 rz 为参照选择对正角（消除 >90° 行进旋转）。"""
        # 真机下视姿态的欧拉约定：翻转由 rx 承载（rx≈±180°, ry≈0°），rz 干净提取
        qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, math.radians(-89.0))
        mock_client.get_pose.return_value = RobotPose(x=0.3, y=0.0, z=0.15, qw=qw, qx=qx, qy=qy, qz=qz)
        await service.pick_at(_target(angle_deg=20.0))
        hover = mock_client.movel.call_args[0][0]
        assert math.degrees(hover.rz) == pytest.approx(-70.0)


class TestGripEccentricityRetreat:
    """杯尖偏心抓取回退（issue #658）：[Rz(rz_ref) − Rz(rz_pick)]·w 回退法兰指令 XY。

    rz_ref = 拍照位姿 rz（anchor/观察位基准）——该处回退恒零，与 anchor 吸收语义一致。
    """

    def test_zero_eccentricity_no_offset(self, service):
        _bind_stack(service, grip_eccentricity_xy=(0.0, 0.0))
        pose = service.compute_pick_target(_target(x=0.35, y=-0.15), current_rz_rad=math.radians(90.0))
        assert (pose.x, pose.y) == pytest.approx((0.35, -0.15))

    def test_reference_rz_zero_offset(self, service):
        """抓取 rz 恰为参照 rz（=拍照位姿 rz）时回退恒零（锁 rz 行为逐位保持）。"""
        _bind_stack(service, grip_eccentricity_xy=(0.003, 0.004))
        pose = service.compute_pick_target(_target(angle_deg=0.0), current_rz_rad=0.0)
        assert (pose.x, pose.y) == pytest.approx((0.3, -0.1), abs=1e-12)

    def test_retreat_at_90deg_alignment(self, service):
        """w=(3,4)mm、抓取 rz 从参照 0° 对正到 90°：回退 = [Rz(0)−Rz(90°)]·w = (7, 1)mm。"""
        _bind_stack(service, grip_eccentricity_xy=(0.003, 0.004))
        pose = service.compute_pick_target(_target(angle_deg=0.0), current_rz_rad=math.radians(90.0))
        assert math.degrees(pose.rz) == pytest.approx(90.0)
        assert pose.x == pytest.approx(0.3 + 0.007, abs=1e-12)
        assert pose.y == pytest.approx(-0.1 + 0.001, abs=1e-12)

    @pytest.mark.asyncio
    async def test_retreat_applies_via_pick_at(self, service, mock_client):
        """端到端：pick_at 读当前位姿 → 就近对正 → 偏心回后进 hover 指令。"""
        _bind_stack(service, grip_eccentricity_xy=(0.005, 0.0))
        qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, math.radians(-89.0))
        mock_client.get_pose.return_value = RobotPose(x=0.3, y=0.0, z=0.15, qw=qw, qx=qx, qy=qy, qz=qz)
        # 拍照位姿 rz=0（单位姿态），θ=20° 就近对正到 -70°（离 -89° 最近）
        await service.pick_at(_target(angle_deg=20.0))
        hover = mock_client.movel.call_args[0][0]
        assert math.degrees(hover.rz) == pytest.approx(-70.0)
        # 回退 = [Rz(0°) − Rz(−70°)]·(5mm, 0) = ((1−cos70°)·5, sin70°·5)mm
        assert hover.x == pytest.approx(0.3 + (1.0 - math.cos(math.radians(70.0))) * 0.005, abs=1e-9)
        assert hover.y == pytest.approx(-0.1 + math.sin(math.radians(70.0)) * 0.005, abs=1e-9)


class TestVerticalityApplication:
    """垂直度校正 ΔR 在抓取/放置合成中的应用（issue #268/#254）。"""

    @staticmethod
    def _tilt_correction(deg: float = 2.0) -> RigidCorrection:
        half = math.radians(deg) / 2.0
        return RigidCorrection(quaternion=(math.cos(half), math.sin(half), 0.0, 0.0))

    def test_pick_applies_verticality_when_provider_set(self, service):
        _bind_stack(service, verticality_correction=self._tilt_correction())
        with_correction = service.compute_pick_target(_target(angle_deg=10.0))
        _bind_stack(service)
        baseline = service.compute_pick_target(_target(angle_deg=10.0))
        assert quaternion_angle_deg(with_correction.quaternion, baseline.quaternion) == pytest.approx(2.0, abs=1e-9)
        # 校正只改姿态，不改位置
        assert (with_correction.x, with_correction.y, with_correction.z) == pytest.approx(
            (baseline.x, baseline.y, baseline.z), abs=1e-12
        )

    def test_raw_place_applies_verticality(self, service):
        _bind_stack(service, verticality_correction=self._tilt_correction())
        with_correction = service.compute_raw_place_target(_target())
        _bind_stack(service)
        baseline = service.compute_raw_place_target(_target())
        assert quaternion_angle_deg(with_correction.quaternion, baseline.quaternion) == pytest.approx(2.0, abs=1e-9)

    def test_explicit_identity_stack_is_identity(self, service):
        _bind_stack(service)
        pose = service.compute_pick_target(_target(angle_deg=10.0))
        assert pose.quaternion == pytest.approx(service.compute_pick_target(_target(angle_deg=10.0)).quaternion)

    def test_place_applies_verticality_correction(self, service):
        correction = RigidCorrection((0.01, 0.0, 0.002), (0.999048222, 0.0, 0.0, 0.043619387))
        _bind_stack(service, verticality_correction=correction)

        pose = service.compute_place_target(_target(x=0.4, y=0.2, z=0.05))

        assert pose.x == pytest.approx(0.41)
        assert pose.y == pytest.approx(0.2)
        assert pose.z == pytest.approx(0.052)
        assert quaternion_angle_deg(pose.quaternion, correction.quaternion) == pytest.approx(0.0, abs=1e-6)


class TestCompensationComposition:
    """放置合成：T_raw ∘ ΔT_mean ∘ 世界系 yaw（学习+板）∘ 工具推压 XY（issue #265/#328，ADR 0013）。"""

    def test_no_provider_matches_legacy_composition(self, service):
        target = _target(x=0.4, y=0.2, z=0.05)
        legacy = service.compute_place_target(target)
        composed = service.compute_place_target_for_tray(target, "T_RED")
        assert (composed.x, composed.y, composed.z) == pytest.approx((legacy.x, legacy.y, legacy.z), abs=1e-12)
        assert composed.quaternion == pytest.approx(legacy.quaternion, abs=1e-12)

    def test_local_correction_then_world_yaw_then_tool_push(self, service):
        _bind_stack(
            service,
            verticality_correction=RigidCorrection((0.001, 0.0, 0.0)),
            tool_push_correction=ToolPushCorrection(forward_m=0.002),
        )

        target = _target(x=0.4, y=0.2, z=0.05)  # 单位拍照位姿态：局部 X 与工具 forward 均朝世界 +X
        pose = service.compute_place_target_for_tray(target, "T_RED")

        assert pose.x == pytest.approx(0.401 + 0.002)
        assert pose.y == pytest.approx(0.2)
        assert pose.z == pytest.approx(0.05)

    def test_tray_key_routed_to_provider(self, service):
        seen: list[str | None] = []

        def provider(tray_key):
            seen.append(tray_key)
            return PlacementCorrectionStack()

        service.set_placement_correction_stack_provider(provider)
        service.compute_place_target_for_tray(_target(), "T_YELLOW")
        assert seen == ["T_YELLOW"]

    def test_compensation_yaw_counterclockwise_with_downward_capture(self, service):
        """符号回归（issue #272）：拍照位/放置姿态法兰 z 朝下（π pitch，与世界 z 反平行）时，
        补偿 yaw 必须绕世界 z 逆时针施加（与视觉角度约定一致）。旧实现（法兰局部最右乘）
        在此姿态下给出 −γ——正是 fake 姿态直立时抓不到的发散根因。

        世界系 yaw 符号数学已锁在 L0 test_compensation.TestApplyWorldCompensation，
        本层以生产数学为 oracle 只锁「provider→组合层→世界系 yaw 通道」接线
        （issue #684 去重，不再手写 rotate_vector+atan2 口诀）。"""
        qw, qx, qy, qz = rpy_to_quaternion(0.0, math.pi, math.radians(-90.0))
        capture = RobotPose(x=0.5, y=0.0, z=0.25, qw=qw, qx=qx, qy=qy, qz=qz)
        target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=0.0, capture_pose=capture)

        baseline = service.compute_place_target_for_tray(target, "T_RED")
        service.set_placement_correction_stack_provider(lambda _tray_key: PlacementCorrectionStack(learned_yaw_deg=2.0))
        corrected = service.compute_place_target_for_tray(target, "T_RED")

        expected = apply_world_compensation(baseline, dx_m=0.0, dy_m=0.0, yaw_deg=2.0)
        assert corrected.quaternion == pytest.approx(expected.quaternion, abs=1e-12)
        # 位置不变（纯 yaw 补偿）
        assert (corrected.x, corrected.y, corrected.z) == pytest.approx((baseline.x, baseline.y, baseline.z), abs=1e-12)

    def test_legacy_method_ignores_compensation_layer(self, service):
        """既有 compute_place_target 语义不变：只吃垂直度与高度偏移，不碰经验补偿层。"""
        _bind_stack(
            service,
            verticality_correction=RigidCorrection((0.001, 0.0, 0.0)),
            learned_yaw_deg=30.0,
            tool_push_correction=ToolPushCorrection(forward_m=0.05),
        )
        pose = service.compute_place_target(_target(x=0.4, y=0.2, z=0.05))
        assert pose.x == pytest.approx(0.401)
        assert pose.y == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_place_at_with_tray_key_applies_compensation(self, service, mock_client):
        _bind_stack(service, tool_push_correction=ToolPushCorrection(left_m=0.003))
        await service.place_at(_target(x=0.4, y=0.2, z=0.05), tray_key="T_RED")
        hover_pose = mock_client.movel.call_args.args[0]
        assert hover_pose.y == pytest.approx(0.203)

    @pytest.mark.asyncio
    async def test_place_at_without_tray_key_unchanged(self, service, mock_client):
        _bind_stack(service, tool_push_correction=ToolPushCorrection(left_m=0.003))
        await service.place_at(_target(x=0.4, y=0.2, z=0.05))
        hover_pose = mock_client.movel.call_args.args[0]
        assert hover_pose.y == pytest.approx(0.2)


class TestPlaceOrientedAt:
    """叠放定向放置（工包 E，issue #1814）：与 place_at 同一三段动作、定向位姿合成。"""

    @staticmethod
    def _carried() -> CarriedOrientation:
        quaternion = rpy_to_quaternion(0.0, 0.0, 0.0)
        grasp = RobotPose(x=0.0, y=0.0, z=0.3, qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3])
        return CarriedOrientation(source_angle_deg=10.0, grasp_pose=grasp)

    @pytest.mark.asyncio
    async def test_command_sequence_matches_place_at(self, service, mock_client):
        """与 place_at 同构：movel(悬停) → descend → release → ascend（共用三段单点）。"""
        result = await service.place_oriented_at(_target(angle_deg=30.0), self._carried())

        assert result is True
        calls = mock_client.method_calls
        assert [call[0] for call in calls] == ["movel", "descend", "release", "ascend"]

    @pytest.mark.asyncio
    async def test_pose_from_oriented_composition(self, service, mock_client, config):
        """悬停位姿 = compute_oriented_place_target（wrap90 角差绕世界 Z 施加）+ hover 间隙。"""
        target = _target(x=0.4, y=0.2, z=0.06, angle_deg=30.0)
        carried = self._carried()

        await service.place_oriented_at(target, carried)

        hover_pose: RobotPose = mock_client.movel.call_args.args[0]
        expected = service.compute_oriented_place_target(target, carried)
        assert hover_pose.x == pytest.approx(expected.x)
        assert hover_pose.y == pytest.approx(expected.y)
        assert hover_pose.z == pytest.approx(expected.z + config.hover_clearance)
        assert hover_pose.quaternion == pytest.approx(expected.quaternion, abs=1e-12)

    def test_compute_oriented_target_ignores_slot_experience_layers(self, service):
        """栈只取杯尖偏心/高度偏移进纯函数：槽位推压经验不改变定向位姿。"""
        target = _target(x=0.4, y=0.2, z=0.06, angle_deg=30.0)
        carried = self._carried()
        plain = service.compute_oriented_place_target(target, carried)

        _bind_stack(service, tool_push_correction=ToolPushCorrection(forward_m=0.003), learned_yaw_deg=2.0)
        stacked = service.compute_oriented_place_target(target, carried)

        assert (stacked.x, stacked.y) == pytest.approx((plain.x, plain.y), abs=1e-12)
        assert stacked.quaternion == pytest.approx(plain.quaternion, abs=1e-12)

    def test_compute_oriented_target_applies_eccentricity(self, service):
        """栈注入杯尖偏心经纯函数生效（高度偏移同栈验证于 L0 纯函数测试）。"""
        _bind_stack(service, grip_eccentricity_xy=(0.01, 0.0))
        target = _target(x=0.4, y=0.2, z=0.06, angle_deg=30.0)
        carried = self._carried()  # ΔRz = wrap90(30 − 10) = 20°，曝光参考 rz = 0
        pose = service.compute_oriented_place_target(target, carried)

        expected_dx = 0.01 * (1.0 - math.cos(math.radians(20.0)))
        expected_dy = 0.01 * (0.0 - math.sin(math.radians(20.0)))
        assert (pose.x, pose.y) == pytest.approx((0.4 + expected_dx, 0.2 + expected_dy), abs=1e-12)


class TestGotoWaypoint:
    """goto_waypoint 点位查询与异常。"""

    @pytest.mark.asyncio
    async def test_missing_waypoint_raises_key_error(self, service):
        """不存在的点位名抛 KeyError。"""
        with pytest.raises(KeyError, match="不存在"):
            await service.goto_waypoint("nonexistent_point")

    @pytest.mark.asyncio
    async def test_existing_waypoint_moves(self, service, mock_client, waypoints):
        """存在的点位正常调用 move_to（内部 movej）。"""
        pose = RobotPose(x=0.5, y=0.3, z=0.12, qw=1.0)
        waypoints.set("test_point", pose, note="测试点")

        result = await service.goto_waypoint("test_point")
        assert result is True
        mock_client.movej.assert_awaited_once()
        actual_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert actual_pose.x == pytest.approx(0.5)
        assert actual_pose.y == pytest.approx(0.3)

    @pytest.mark.asyncio
    async def test_untaught_waypoint_raises(self, service, mock_client):
        """未示教占位点位：抛显式错误，movej 不下发（issue #1027 守卫）。

        默认模板的观测位（SCENE_OBS 等）为全零占位，四元数范数 0 → 未示教。
        直接发全零坐标到 Lua 只会得到不可读的 IK 报错，守卫把它变成显式业务错误。
        """
        with pytest.raises(ValueError, match="未示教"):
            await service.goto_waypoint(SCENE_OBS)
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_go_home_untaught_home_raises(self, service, mock_client):
        """未示教 HOME：go_home 抛显式错误，不直发模板坐标（issue #1027 根因）。

        新现场（waypoints.json 缺失落盘默认模板）的 HOME 为全零占位，必须示教后才能复位；
        模板坐标 (0,-0.2,0.15,法兰朝上) 是占位值不是安全复位目标（ADR 0003 遗留，
        此处补上「home 必须显式示教」守卫）。
        """
        with pytest.raises(ValueError, match="未示教"):
            await service.go_home()
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_go_home_taught_home_moves(self, service, mock_client, waypoints):
        """已示教 HOME：go_home 正常走 home 点位 -> move_to -> movej。"""
        waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")

        result = await service.go_home()
        assert result is True
        mock_client.movej.assert_awaited_once()
        actual_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert actual_pose.x == pytest.approx(0.3)
        assert actual_pose.y == pytest.approx(-0.2)


class TestSoftLimits:
    """软限幅目标预检（仅 Z 下限 = 极限层）：越界抛 ValueError，命令不下发。

    只校验运动命令的目标位姿；机械臂自身插值轨迹不监控。
    XY 平面无任何限制；go_home / rotate_rel / grip 等不受限；
    pick/place 对合成目标位姿的 Z 做下限预检（issue #125 撞机修复：
    抓放曾绕过预检，过期绝对高度配置直接撞向台面）。
    """

    @pytest.mark.asyncio
    async def test_move_to_z_below_lower_rejected(self, service, mock_client):
        """move_to 目标 z < z_lower_m → 抛错，movej 不下发。"""
        with pytest.raises(ValueError, match="低于下限"):
            await service.move_to(RobotPose(x=0.3, y=0.0, z=-0.01, qw=1.0))
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_move_to_xy_far_allowed(self, service, mock_client):
        """XY 平面无限制：大范围 XY 目标只要 z 合法即放行。"""
        result = await service.move_to(RobotPose(x=0.9, y=0.0, z=0.15, qw=1.0))
        assert result is True
        mock_client.movej.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_move_to_at_boundary_allowed(self, service, mock_client):
        """目标恰在边界上（z == z_lower_m）放行。"""
        result = await service.move_to(RobotPose(x=0.3, y=0.0, z=0.0, qw=1.0))
        assert result is True
        mock_client.movej.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_move_line_to_z_below_lower_rejected(self, service, mock_client):
        """move_line_to 同样预检，越界 movel 不下发。"""
        with pytest.raises(ValueError, match="低于下限"):
            await service.move_line_to(RobotPose(x=0.3, y=0.0, z=-0.01, qw=1.0))
        mock_client.movel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_move_rel_z_below_lower_rejected(self, service, mock_client):
        """move_rel：先读当前位姿算目标，z 方向下探越过下限抛错，move_rel 不下发。"""
        mock_client.get_pose.return_value = RobotPose(x=0.3, y=0.0, z=0.01, qw=1.0)
        with pytest.raises(ValueError, match="低于下限"):
            await service.move_rel(0.0, 0.0, -0.02)  # 0.01-0.02=-0.01 < 0.0
        mock_client.move_rel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_move_rel_within_limits_allowed(self, service, mock_client):
        """move_rel：目标在限幅内正常下发。"""
        mock_client.get_pose.return_value = RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0)
        result = await service.move_rel(0.01, 0.0, -0.01)
        assert result is True
        mock_client.move_rel.assert_awaited_once_with(0.01, 0.0, -0.01, SpeedGear.MEDIUM)

    @pytest.mark.asyncio
    async def test_move_rel_xy_far_allowed(self, service, mock_client):
        """move_rel：XY 目标再远也不受限（仅 z 受限）。"""
        mock_client.get_pose.return_value = RobotPose(x=0.84, y=0.0, z=0.15, qw=1.0)
        result = await service.move_rel(0.05, 0.0, 0.0)
        assert result is True
        mock_client.move_rel.assert_awaited_once_with(0.05, 0.0, 0.0, SpeedGear.MEDIUM)

    @pytest.mark.asyncio
    async def test_goto_waypoint_target_out_of_limits_rejected(self, service, mock_client, waypoints):
        """goto_waypoint 经 move_to 收口：点位目标越界抛错。"""
        waypoints.set("too_low", RobotPose(x=0.3, y=0.0, z=-0.05, qw=1.0))
        with pytest.raises(ValueError, match="低于下限"):
            await service.goto_waypoint("too_low")
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_go_home_uses_move_to_not_client_command(self, service, mock_client, waypoints):
        """go_home 走 home 命名点位 -> move_to -> movej，不调用 client.go_home。"""
        waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")
        await service.go_home()
        await service.rotate_rel(0.1, 0.0, 0.0)
        # go_home 经 goto_waypoint -> move_to -> movej，不再走 client.go_home
        mock_client.go_home.assert_not_awaited()
        mock_client.movej.assert_awaited_once()
        mock_client.rotate_rel.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pick_at_blocked_by_z_lower(self, service, mock_client, config):
        """抓放目标位姿 Z 低于 z_lower_m → 抛错，movel/descend 均不下发。

        回归（issue #125 撞机）：现场 z_lower_m=0.22、hover 目标 0.15 时 pick_at
        曾绕过预检直接下发 movej，臂撞向台面触发保护性停止。
        """
        config.z_lower_m = 0.10  # 轻触位 0.05 < 0.10
        with pytest.raises(ValueError, match="低于下限"):
            await service.pick_at(_target())  # _target 默认工作高度 z=0.05
        mock_client.movel.assert_not_awaited()
        mock_client.descend.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_place_at_blocked_by_z_lower(self, service, mock_client, config):
        """place_at 同款：最低点越界抛错，命令不下发。"""
        config.z_lower_m = 0.10
        with pytest.raises(ValueError, match="低于下限"):
            await service.place_at(_target())
        mock_client.movel.assert_not_awaited()
        mock_client.descend.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pick_at_within_z_lower_executes(self, service, mock_client, config):
        """轻触位在下限之上时抓放完整执行（下限不误伤正常吸取）。"""
        config.z_lower_m = 0.04
        result = await service.pick_at(_target())
        assert result is True
        assert mock_client.movel.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.grip.await_count == 1
        assert mock_client.ascend.await_count == 1

    @pytest.mark.asyncio
    async def test_pick_at_rejects_non_positive_hover_clearance(self, service, mock_client, config):
        """悬停余量非正数时抛错且不下发运动。"""
        config.hover_clearance = 0.0
        with pytest.raises(ValueError, match="配置错误"):
            await service.pick_at(_target())
        mock_client.movel.assert_not_awaited()


class TestConfigSpeedGears:
    """速度挡位从 AppConfig 接线（issue #138）：默认分支读 config，显式参数优先。"""

    @pytest.mark.asyncio
    async def test_pick_at_default_speeds_from_config(self, service, mock_client, config):
        """speeds=None 时三段挡位取 config 的 speed_gear_hover/descend/ascend。"""
        config.speed_gear_hover = "FAST"
        config.speed_gear_descend = "VERY_SLOW"
        config.speed_gear_ascend = "SLOW"

        await service.pick_at(_target())

        expected = config.hover_clearance
        hover_pose = mock_client.movel.call_args.args[0]
        mock_client.movel.assert_awaited_once_with(hover_pose, "FAST")
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), "VERY_SLOW")
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), "SLOW")

    @pytest.mark.asyncio
    async def test_place_at_default_speeds_from_config(self, service, mock_client, config):
        config.speed_gear_hover = "FAST"
        config.speed_gear_descend = "VERY_SLOW"
        config.speed_gear_ascend = "SLOW"

        await service.place_at(_target())

        expected = config.hover_clearance
        hover_pose = mock_client.movel.call_args.args[0]
        mock_client.movel.assert_awaited_once_with(hover_pose, "FAST")
        mock_client.descend.assert_awaited_once_with(pytest.approx(expected), "VERY_SLOW")
        mock_client.ascend.assert_awaited_once_with(pytest.approx(expected), "SLOW")

    @pytest.mark.asyncio
    async def test_hot_update_takes_effect_on_next_command(self, service, mock_client, config):
        """GUI 热更新（配置事务换内存，issue #309）后下一条命令即用新挡位。"""
        await service.pick_at(_target())
        assert mock_client.movel.call_args.args[1] == "MEDIUM"

        config.speed_gear_hover = "FAST"  # 读 live 字段：换内存即生效
        await service.pick_at(_target())
        assert mock_client.movel.call_args.args[1] == "FAST"

    @pytest.mark.asyncio
    async def test_explicit_speeds_override_config(self, service, mock_client, config):
        """显式传入 PickPlaceSpeeds 优先于 config。"""
        config.speed_gear_hover = "VERY_SLOW"

        await service.pick_at(_target(), PickPlaceSpeeds(hover="FAST"))

        assert mock_client.movel.call_args.args[1] == "FAST"

    @pytest.mark.asyncio
    async def test_invalid_config_gear_rejected_before_any_motion(self, service, mock_client, config):
        """config 里挡位非法（手改 .env 出错）→ 任何运动前抛 ValueError。"""
        config.speed_gear_descend = "turbo"
        with pytest.raises(ValueError, match="速度挡位"):
            await service.pick_at(_target())
        mock_client.movel.assert_not_awaited()
        mock_client.descend.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_long_moves_default_to_travel_gear(self, service, mock_client, config, waypoints):
        """move_to/move_line_to/go_home/goto_waypoint 缺省走 travel 挡位。"""
        config.speed_gear_travel = "FAST"
        pose = RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0)
        waypoints.set("wp", pose)
        waypoints.set(HOME, pose, note="原点")  # 未示教守卫（issue #1027）要求先示教 HOME

        await service.move_to(pose)
        await service.move_line_to(pose)
        await service.go_home()
        await service.goto_waypoint("wp")

        mock_client.movej.assert_awaited_with(pose, "FAST")
        mock_client.movel.assert_awaited_once_with(pose, "FAST")
        # go_home 经 goto_waypoint -> move_to -> movej，不走 client.go_home
        mock_client.go_home.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_explicit_gear_overrides_travel(self, service, mock_client, config):
        """显式挡位优先于 travel（标定流程靠这个走 calibration 挡位）。"""
        config.speed_gear_travel = "FAST"
        pose = RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0)

        await service.move_to(pose, "VERY_SLOW")

        mock_client.movej.assert_awaited_once_with(pose, "VERY_SLOW")

    @pytest.mark.asyncio
    async def test_jog_moves_unaffected_by_travel(self, service, mock_client, config):
        """精细点动 move_rel/rotate_rel 保持 MEDIUM 默认，不随 travel 加速。"""
        config.speed_gear_travel = "FAST"

        await service.move_rel(0.01, 0.0, 0.0)
        await service.rotate_rel(0.1, 0.0, 0.0)

        mock_client.move_rel.assert_awaited_once_with(0.01, 0.0, 0.0, SpeedGear.MEDIUM)
        mock_client.rotate_rel.assert_awaited_once_with(0.1, 0.0, 0.0, SpeedGear.MEDIUM)

    @pytest.mark.asyncio
    async def test_reset_home_uses_travel_gear(self, service, mock_client, config, waypoints):
        """reset 的回原点走 travel 挡位（经 go_home -> goto_waypoint -> move_to）。"""
        config.speed_gear_travel = "SLOW"
        waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")  # 守卫（#1027）要求先示教

        await service.reset()

        # go_home 走 home 点位 -> move_to -> movej，不走 client.go_home
        mock_client.go_home.assert_not_awaited()
        mock_client.movej.assert_awaited_once()
        # movej 收到的挡位 = travel
        assert mock_client.movej.call_args.args[1] == "SLOW"
        # movej 收到的 pose = home 点位
        home_pose = waypoints.get(HOME)
        actual_pose = mock_client.movej.call_args.args[0]
        assert actual_pose.x == pytest.approx(home_pose.x)
        assert actual_pose.y == pytest.approx(home_pose.y)
        assert actual_pose.z == pytest.approx(home_pose.z)

    @pytest.mark.asyncio
    async def test_go_home_target_pose_from_home_waypoint(self, service, mock_client, waypoints):
        """go_home 目标 pose 来自 home 命名点位（改点位坐标后 move_to 收到对应值）。"""
        custom_pose = RobotPose(x=0.5, y=0.1, z=0.2, qw=1.0)
        waypoints.set(HOME, custom_pose)

        await service.go_home()

        mock_client.go_home.assert_not_awaited()
        mock_client.movej.assert_awaited_once()
        actual = mock_client.movej.call_args.args[0]
        assert actual.x == pytest.approx(0.5)
        assert actual.y == pytest.approx(0.1)
        assert actual.z == pytest.approx(0.2)

    def test_calibration_gear_property(self, service, config):
        """标定挡位属性透传 config.speed_gear_calibration。"""
        assert service.calibration_gear == "SLOW"
        config.speed_gear_calibration = "VERY_SLOW"
        assert service.calibration_gear == "VERY_SLOW"


class TestSuctionSettle:
    """吸盘时序回归（issue #162）：grip/release 完成后必须等 settle 才能 ascend。

    事故原型：place_at 内 release 完成与 ascend 发起间隔 0ms，物理真空未泄，
    机械臂把物块带上移、中途掉落，后续任务连锁崩溃。
    """

    @staticmethod
    def _recorder(mock_client, events):
        """给 release/grip/ascend 挂时间戳记录（call 发起时刻）。"""
        import time

        def rec(name):
            async def _impl(*a, **kw):
                events.append((name, time.monotonic()))
                return True

            return _impl

        mock_client.grip.side_effect = rec("grip")
        mock_client.release.side_effect = rec("release")
        mock_client.ascend.side_effect = rec("ascend")

    @pytest.mark.asyncio
    async def test_place_at_waits_release_settle_before_ascend(self, service, mock_client, config):
        """place_at：release 与 ascend 的间隔 >= config.release_settle_s。"""
        config.release_settle_s = 0.05
        events = []
        self._recorder(mock_client, events)

        await service.place_at(_target())

        t_release = next(t for n, t in events if n == "release")
        t_ascend = next(t for n, t in events if n == "ascend")
        assert t_ascend - t_release >= 0.05

    @pytest.mark.asyncio
    async def test_pick_at_waits_grip_settle_before_ascend(self, service, mock_client, config):
        """pick_at：grip 与 ascend 的间隔 >= config.grip_settle_s。"""
        config.grip_settle_s = 0.05
        events = []
        self._recorder(mock_client, events)

        await service.pick_at(_target())

        t_grip = next(t for n, t in events if n == "grip")
        t_ascend = next(t for n, t in events if n == "ascend")
        assert t_grip is not None and t_ascend - t_grip >= 0.05

    def test_settle_defaults_cover_physical_delay(self, config):
        """默认 settle：release 1.5s（残压泄放，叠加 Lua 端 0.5s 盲等共 2.0s）、grip 0.5s。"""
        assert config.release_settle_s == 1.5
        assert config.grip_settle_s == 0.5


class TestResetChecked:
    """严格复位（工包 F，issue #1815）：回执校验链，任一环节失败不清闩。"""

    @staticmethod
    def _teach_home(waypoints, pose=None):
        from testkit_data import HOME as HOME_NAME

        waypoints.set(HOME_NAME, pose if pose is not None else RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))

    @pytest.mark.asyncio
    async def test_all_commands_completed(self, service, mock_client, waypoints):
        """连接在场 + HOME 已示教 + 全部命令成功 + 位姿在容差内 → True 回执。"""
        self._teach_home(waypoints)
        mock_client.get_pose.return_value = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

        receipt = await service.reset_checked()

        assert receipt.commands_completed is True
        assert receipt.reason is None
        assert receipt.home_pose == RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
        mock_client.release.assert_awaited()
        mock_client.movej.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_disconnected_returns_false_without_commands(self, service, mock_client, waypoints):
        """未连接：False 回执、不下发任何命令（严格入口不静默跳过）。"""
        self._teach_home(waypoints)
        mock_client.is_connected = False

        receipt = await service.reset_checked()

        assert receipt.commands_completed is False
        assert receipt.reason is not None and "未连接" in receipt.reason
        mock_client.release.assert_not_awaited()
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_home_untaught_returns_false(self, service, mock_client, waypoints):
        """HOME 未示教（全零占位）：False 回执，不把占位坐标发往机械臂（issue #1027）。"""
        receipt = await service.reset_checked()

        assert receipt.commands_completed is False
        assert receipt.reason is not None and "未示教" in receipt.reason
        mock_client.release.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_release_failure_returns_false(self, service, mock_client, waypoints):
        """RELEASE 指令失败：False 回执，不发起回 HOME。"""
        from embodied_agent.robot.client import RobotCommandError

        self._teach_home(waypoints)
        mock_client.release.side_effect = RobotCommandError("AUBO 执行失败: RELEASE")

        receipt = await service.reset_checked()

        assert receipt.commands_completed is False
        assert receipt.reason is not None and "复位命令失败" in receipt.reason
        mock_client.movej.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_home_motion_false_returns_false(self, service, mock_client, waypoints):
        """回 HOME 返回 False（运动未完成）：False 回执。"""
        self._teach_home(waypoints)
        mock_client.movej.return_value = False

        receipt = await service.reset_checked()

        assert receipt.commands_completed is False
        assert receipt.reason is not None and "回 HOME 未完成" in receipt.reason

    @pytest.mark.asyncio
    async def test_pose_off_home_returns_false_with_pose(self, service, mock_client, waypoints):
        """最终 GETPOSE 偏离 HOME 超容差：False 回执且携带实测位姿（命令 OK ≠ 在位）。"""
        self._teach_home(waypoints)
        mock_client.get_pose.return_value = RobotPose(x=0.5, y=-0.2, z=0.15, qw=1.0)

        receipt = await service.reset_checked()

        assert receipt.commands_completed is False
        assert receipt.reason is not None and "偏离 HOME" in receipt.reason
        assert receipt.home_pose == RobotPose(x=0.5, y=-0.2, z=0.15, qw=1.0)
