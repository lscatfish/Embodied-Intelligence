# SPDX-License-Identifier: Apache-2.0
"""ΔT_mean 折算迁移测试（issue #331 切片 1，ADR 0013）。

四个层次：
1. swing/twist 分解与折算纯数学；
2. 跨 RZ 平行度性质（垂直度作为法兰局部常量，任意 rz 间相对旋转恒为纯世界 z）；
3. 端到端位姿等价（旧链 T0·ΔR·ΔT 与新链 ΔR'∘Rz(γw)∘推压∘高度 在任意 rz 下终态一致）；
4. 编排（指纹链失效/重绑、幂等、陈旧经验处置）。
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import synthetic_model  # noqa: E402

from embodied_agent.calibration.compensation.core import SharedYawEstimator, ToolPushEstimator  # noqa: E402
from embodied_agent.calibration.compensation.store import ExperienceState, PlacementCompensationStore  # noqa: E402
from embodied_agent.calibration.placement.correction import (  # noqa: E402
    PlacementCorrectionStore,
    PlacementSample,
    resolve_calibration_fingerprints,
)
from embodied_agent.calibration.placement.migration import (  # noqa: E402
    plan_placement_migration,
    run_placement_migration,
    split_swing_twist,
)
from embodied_agent.calibration.verticality.math import VerticalityStore  # noqa: E402
from embodied_agent.camera.store import CameraModelStore, PlaneArchives  # noqa: E402
from robot_protocol.compensation_math import (  # noqa: E402  # noqa: E402
    RigidCorrection,
    ToolPushCorrection,
    apply_correction,
    apply_world_compensation,
)
from robot_protocol.pose import (  # noqa: E402
    RobotPose,
    quaternion_angle_deg,
    quaternion_inverse,
    quaternion_multiply,
    rpy_to_quaternion,
)

_CAPTURE = RobotPose(
    x=0.5,
    y=0.0,
    z=0.25,
    **dict(zip(("qw", "qx", "qy", "qz"), rpy_to_quaternion(math.pi, 0.0, math.radians(-90.0)), strict=True)),
)


def _make_camera_store(tmp_path) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore；参考姿态钉为 _CAPTURE（迁移基准）。

    迁移只消费 stored_model.model.reference_pose 的 rx/ry（ADDR 0013 折算基准），
    合成几何与真机姿态无关，仅替换参考姿态元数据即可对齐断言。
    """
    store = CameraModelStore(tmp_path / "camera_model.json")
    model = replace(synthetic_model(), reference_pose=_CAPTURE)
    store.publish(model, plane_archives=PlaneArchives(slot_floor_touch_z=0.09, table_touch_z=0.09))
    return store


def _rpy_correction(roll_deg=0.0, pitch_deg=0.0, yaw_deg=0.0, translation=(0.0, 0.0, 0.0)) -> RigidCorrection:
    return RigidCorrection(
        translation=translation,
        quaternion=rpy_to_quaternion(math.radians(roll_deg), math.radians(pitch_deg), math.radians(yaw_deg)),
    )


class TestSwingTwist:
    def test_pure_yaw_is_all_twist(self):
        swing, twist_deg = split_swing_twist(rpy_to_quaternion(0.0, 0.0, math.radians(1.5)))
        assert quaternion_angle_deg(swing, (1.0, 0.0, 0.0, 0.0)) == pytest.approx(0.0, abs=1e-9)
        assert twist_deg == pytest.approx(1.5, abs=1e-9)

    def test_pure_roll_is_all_swing(self):
        swing, twist_deg = split_swing_twist(rpy_to_quaternion(math.radians(0.8), 0.0, 0.0))
        assert quaternion_angle_deg(swing, rpy_to_quaternion(math.radians(0.8), 0.0, 0.0)) == pytest.approx(
            0.0, abs=1e-9
        )
        assert twist_deg == pytest.approx(0.0, abs=1e-9)

    def test_swing_twist_reconstructs_original(self):
        q = rpy_to_quaternion(math.radians(0.8), math.radians(-0.5), math.radians(1.2))
        swing, twist_deg = split_swing_twist(q)
        twist = rpy_to_quaternion(0.0, 0.0, math.radians(twist_deg))
        recombined = quaternion_multiply(swing, twist)
        assert quaternion_angle_deg(recombined, q) == pytest.approx(0.0, abs=1e-9)


class TestPlan:
    def test_translation_projection_with_ideal_flip_base(self):
        """理想朝下参考姿态（roll=π）：局部 (tx,ty,tz) → forward=tx, left=−ty, 高度=−tz。"""
        base = rpy_to_quaternion(math.pi, 0.0, 0.0)
        plan = plan_placement_migration(
            correction=_rpy_correction(translation=(0.002, 0.001, -0.0005)),
            base_quaternion=base,
        )
        assert plan.tool_push.forward_m == pytest.approx(0.002, abs=1e-12)
        assert plan.tool_push.left_m == pytest.approx(-0.001, abs=1e-12)
        assert plan.height_offset_m == pytest.approx(0.0005, abs=1e-12)

    def test_local_yaw_conjugates_to_negated_world_yaw_when_flange_down(self):
        """法兰朝下（局部 z 与世界 z 反平行）：局部 +yaw 共轭为世界 −yaw（issue #272 同一符号事实）。"""
        base = rpy_to_quaternion(math.pi, 0.0, 0.0)
        plan = plan_placement_migration(
            correction=_rpy_correction(yaw_deg=1.2),
            base_quaternion=base,
        )
        assert plan.world_yaw_deg == pytest.approx(-1.2, abs=1e-9)
        # swing 部分为零：纯 yaw 不污染垂直度
        assert plan.verticality_swing.angle_deg == pytest.approx(0.0, abs=1e-9)

    def test_roll_pitch_goes_to_swing_not_yaw(self):
        base = rpy_to_quaternion(math.pi, 0.0, 0.0)
        plan = plan_placement_migration(
            correction=_rpy_correction(roll_deg=0.8, pitch_deg=-0.5),
            base_quaternion=base,
        )
        # swing 幅值 = roll/pitch 合成角 ≈ sqrt(0.8² + 0.5²)
        assert plan.verticality_swing.angle_deg == pytest.approx(math.hypot(0.8, 0.5), abs=0.01)
        # 纯 roll/pitch 的世界 yaw 残余 = 二阶伪影（roll×pitch ≈ 0.0035°），可忽略
        assert plan.world_yaw_deg == pytest.approx(0.0, abs=0.01)


class TestCrossRzParallelism:
    """跨 RZ 平行度数学性质（ADR 0013 验收）：法兰局部常量校正在任意 rz 下保持杯轴倾斜关系。"""

    def test_relative_rotation_between_rz_is_pure_world_z(self):
        delta_r = _rpy_correction(roll_deg=1.5, pitch_deg=-0.8, yaw_deg=0.3)
        rx, ry = math.pi, 0.02
        rz_values = [-44.0, -10.0, 0.0, 30.0, 44.0, 89.0]
        quaternions = [
            quaternion_multiply(rpy_to_quaternion(rx, ry, math.radians(rz)), delta_r.quaternion) for rz in rz_values
        ]
        for index, rz in enumerate(rz_values):
            relative = quaternion_multiply(quaternions[index], quaternion_inverse(quaternions[0]))
            # 相对旋转必须是纯世界 z：x/y 分量恒零
            assert relative[1] == pytest.approx(0.0, abs=1e-12)
            assert relative[2] == pytest.approx(0.0, abs=1e-12)
            relative_yaw_deg = math.degrees(2.0 * math.atan2(relative[3], relative[0]))
            assert relative_yaw_deg == pytest.approx(rz - rz_values[0], abs=1e-9)


class TestEndPoseEquivalence:
    """迁移前后同一目标在任意 rz 下最终放置位姿一致（二阶小量内）。"""

    @pytest.mark.parametrize("rz_deg", [-44.0, -10.0, 0.0, 30.0, 44.0, 89.0])
    def test_migrated_chain_matches_legacy_chain(self, rz_deg):
        rx, ry = math.pi, 0.02
        delta_r = _rpy_correction(roll_deg=1.2, pitch_deg=-0.6)
        delta_t = _rpy_correction(roll_deg=0.8, pitch_deg=0.5, yaw_deg=1.2, translation=(0.002, 0.001, -0.0005))

        target_pose = RobotPose(
            x=0.4,
            y=0.2,
            z=0.05,
            **dict(zip(("qw", "qx", "qy", "qz"), rpy_to_quaternion(rx, ry, math.radians(rz_deg)), strict=True)),
        )
        # 旧链：T0·ΔR·ΔT
        legacy = apply_correction(apply_correction(target_pose, delta_r), delta_t)

        # 新链：T0·(ΔR⊗swing) → 世界 yaw → 工具推压 XY → 高度偏移
        base = quaternion_multiply(rpy_to_quaternion(rx, ry, 0.0), delta_r.quaternion)
        plan = plan_placement_migration(correction=delta_t, base_quaternion=base)
        new_delta_r = RigidCorrection(
            quaternion=quaternion_multiply(delta_r.quaternion, plan.verticality_swing.quaternion)
        )
        pose = apply_correction(target_pose, new_delta_r)
        pose = apply_world_compensation(pose, dx_m=0.0, dy_m=0.0, yaw_deg=plan.world_yaw_deg)
        push_dx, push_dy = plan.tool_push.to_world_xy(pose.quaternion)
        pose = apply_world_compensation(pose, dx_m=push_dx, dy_m=push_dy, yaw_deg=0.0)
        pose = RobotPose(
            x=pose.x,
            y=pose.y,
            z=pose.z + plan.height_offset_m,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )

        assert pose.x == pytest.approx(legacy.x, abs=1e-4)
        assert pose.y == pytest.approx(legacy.y, abs=1e-4)
        assert pose.z == pytest.approx(legacy.z, abs=1e-4)
        assert quaternion_angle_deg(pose.quaternion, legacy.quaternion) == pytest.approx(0.0, abs=0.05)


def _save_sample(store: PlacementCorrectionStore, fingerprints: dict[str, str], correction: RigidCorrection) -> None:
    store.save_sample(
        PlacementSample.create(
            block_color="RED",
            tray_color="BLUE",
            layer_fingerprints=fingerprints,
            raw_pose=_CAPTURE,
            approach_pose=_CAPTURE,
            actual_pose=_CAPTURE,
            correction=correction,
            abnormal=False,
            active=True,
            evidence={},
        )
    )


class TestRunMigration:
    def test_full_migration_rebinds_experience_and_invalidates_samples(self, tmp_path):
        placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
        verticality_store = VerticalityStore(calibration_root=tmp_path)
        compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
        store = _make_camera_store(tmp_path)

        delta_r = _rpy_correction(roll_deg=1.2, pitch_deg=-0.6)
        verticality_store.save(delta_r, reference={"source": "test"})
        old_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        delta_t = _rpy_correction(roll_deg=0.8, yaw_deg=1.2, translation=(0.002, 0.001, -0.0005))
        _save_sample(placement_store, old_fingerprints, delta_t)
        compensation_store.save_state(
            ExperienceState(
                old_fingerprints,
                True,
                True,
                SharedYawEstimator().observed(-0.4)[0],
                tool_push_estimator=ToolPushEstimator(correction=ToolPushCorrection(forward_m=-0.001), sample_count=2),
            )
        )

        audit = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )

        assert audit is not None
        # ΔR 并入 swing（swing 由分解取得：含 yaw 的 ΔT 其 swing 不是纯 roll）
        swing, _twist = split_swing_twist(delta_t.quaternion)
        expected_delta_r = quaternion_multiply(delta_r.quaternion, swing)
        assert quaternion_angle_deg(verticality_store.load().quaternion, expected_delta_r) == pytest.approx(
            0.0, abs=1e-9
        )
        # 旧样本随指纹变化自动失效
        new_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        assert placement_store.current_correction(new_fingerprints) == RigidCorrection()
        # 经验以新指纹重绑，迁移增量叠加到既有估计
        state = compensation_store.load_state()
        assert state.is_bound_to(new_fingerprints)
        base = quaternion_multiply(rpy_to_quaternion(_CAPTURE.rx, _CAPTURE.ry, 0.0), delta_r.quaternion)
        plan = plan_placement_migration(correction=delta_t, base_quaternion=base)
        assert state.estimator.yaw_deg == pytest.approx(-0.4 + plan.world_yaw_deg, abs=1e-9)
        assert state.tool_push_estimator.correction.forward_m == pytest.approx(
            -0.001 + plan.tool_push.forward_m, abs=1e-12
        )
        assert state.tool_push_estimator.correction.left_m == pytest.approx(plan.tool_push.left_m, abs=1e-12)
        # 高度偏移与审计落盘
        assert placement_store.load_place_height_offset() == pytest.approx(plan.height_offset_m, abs=1e-12)
        assert placement_store.migration_audit_path.exists()

    def test_idempotent_second_run_returns_none(self, tmp_path):
        placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
        verticality_store = VerticalityStore(calibration_root=tmp_path)
        compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
        store = _make_camera_store(tmp_path)
        verticality_store.save(_rpy_correction(roll_deg=1.0), reference={"source": "test"})
        old_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        _save_sample(placement_store, old_fingerprints, _rpy_correction(roll_deg=0.5, translation=(0.001, 0.0, 0.0)))

        first = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )
        second = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )
        assert first is not None
        assert second is None  # 旧样本已随指纹失效，ΔT_mean 恒等 → 不再迁移

    def test_nothing_to_migrate(self, tmp_path):
        audit = run_placement_migration(
            placement_store=PlacementCorrectionStore(calibration_root=tmp_path),
            verticality_store=VerticalityStore(calibration_root=tmp_path),
            compensation_store=PlacementCompensationStore(calibration_root=tmp_path),
            camera_model_store=_make_camera_store(tmp_path),
        )
        assert audit is None

    def test_stale_experience_keeps_only_migrated_values(self, tmp_path):
        """绑着更早一代指纹的失效经验：旧学习值本就不生效，只保留几何迁移增量。"""
        placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
        verticality_store = VerticalityStore(calibration_root=tmp_path)
        compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
        store = _make_camera_store(tmp_path)
        old_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        delta_t = _rpy_correction(yaw_deg=1.0, translation=(0.002, 0.0, 0.0))
        _save_sample(placement_store, old_fingerprints, delta_t)
        compensation_store.save_state(
            ExperienceState(
                {"source": "stale_fp"},  # 绑着别的指纹 = 失效经验
                True,
                True,
                SharedYawEstimator().observed(-9.9)[0],
                tool_push_estimator=ToolPushEstimator(correction=ToolPushCorrection(forward_m=-0.009), sample_count=7),
            )
        )

        audit = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )

        assert audit is not None
        assert audit["experience_migrated_values"] is False
        state = compensation_store.load_state()
        new_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        assert state.is_bound_to(new_fingerprints)
        base = rpy_to_quaternion(_CAPTURE.rx, _CAPTURE.ry, 0.0)
        plan = plan_placement_migration(correction=delta_t, base_quaternion=base)
        # 只剩迁移增量：陈旧的 -9.9° / -9mm 不带入新经验
        assert state.estimator.yaw_deg == pytest.approx(plan.world_yaw_deg, abs=1e-9)
        assert state.tool_push_estimator.correction == plan.tool_push
