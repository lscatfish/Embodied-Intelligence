# SPDX-License-Identifier: Apache-2.0
"""ΔT_mean 折算迁移测试（issue #331 切片 1，ADR 0013）。

四个层次：
1. swing/twist 分解与折算纯数学；
2. 跨 RZ 平行度性质（垂直度作为法兰局部常量，任意 rz 间相对旋转恒为纯世界 z）；
3. 端到端位姿等价（旧链 T0·ΔR·ΔT 与新链 ΔR'∘Rz(γw)∘推压∘高度 在任意 rz 下终态一致）；
4. 编排（指纹链失效/重绑、幂等、陈旧经验处置）。
"""

from __future__ import annotations

import json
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

    def test_post_migration_debug_sample_not_migrated_again(self, tmp_path):
        """issue #1046：迁移完成后经调试页（ADR 0013 后定位调试工具）新采的样本，
        绑的是迁移后当前指纹、非恒等——重启时不得再次折算进生产通道。

        现场最常见形态：纯 yaw/XY 残差（swing=identity，roll/pitch 已被垂直度
        ΔR 吸收），此时再次迁移不翻指纹、样本不失效，若无代际边界则形成
        每次重启叠加一次的棘轮。
        """
        placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
        verticality_store = VerticalityStore(calibration_root=tmp_path)
        compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
        store = _make_camera_store(tmp_path)
        verticality_store.save(_rpy_correction(roll_deg=1.0), reference={"source": "test"})
        old_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        _save_sample(placement_store, old_fingerprints, _rpy_correction(yaw_deg=0.9, translation=(0.002, 0.0, 0.0)))

        first = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )
        assert first is not None

        # 迁移后新采调试样本：与迁移检测同一指纹口径（会话 start 时 resolve），
        # correction 为 mm 级生产通道等效值（远超恒等阈值）
        new_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        _save_sample(placement_store, new_fingerprints, _rpy_correction(yaw_deg=0.8, translation=(0.001, 0.0005, 0.0)))
        state_before = compensation_store.load_state()
        height_before = placement_store.load_place_height_offset()

        second = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )

        assert second is None  # 代际一致：当前世界已是迁移后世界，不再折算
        state_after = compensation_store.load_state()
        assert state_after.estimator.yaw_deg == pytest.approx(state_before.estimator.yaw_deg, abs=1e-12)
        assert state_after.tool_push_estimator.correction == state_before.tool_push_estimator.correction
        assert placement_store.load_place_height_offset() == pytest.approx(height_before, abs=1e-12)

    def test_fingerprint_change_after_migration_allows_remigration(self, tmp_path):
        """issue #1046 边界：重测垂直度（代际不一致）后新采样本按既有判据正常折算。

        指纹变化意味着旧代际样本/经验已按失效链自动作废，新样本是新世界的
        存量——代际标记不得误拦（跨代际迁移等价于存量重建，非双重计数）。
        """
        placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
        verticality_store = VerticalityStore(calibration_root=tmp_path)
        compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
        store = _make_camera_store(tmp_path)
        verticality_store.save(_rpy_correction(roll_deg=1.0), reference={"source": "test"})
        old_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        _save_sample(placement_store, old_fingerprints, _rpy_correction(yaw_deg=0.9, translation=(0.002, 0.0, 0.0)))

        first = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )
        assert first is not None

        # 重测垂直度 → 指纹变化；此后新采样本绑新代际指纹
        verticality_store.save(_rpy_correction(roll_deg=1.5), reference={"source": "retest"})
        retest_fingerprints = resolve_calibration_fingerprints(
            store, verticality_fingerprint=verticality_store.fingerprint()
        )
        _save_sample(placement_store, retest_fingerprints, _rpy_correction(yaw_deg=0.6, translation=(0.0012, 0.0, 0.0)))

        audit = run_placement_migration(
            placement_store=placement_store,
            verticality_store=verticality_store,
            compensation_store=compensation_store,
            camera_model_store=store,
        )

        assert audit is not None  # 代际不一致 → 走既有判据，存量折算正常执行
        assert compensation_store.load_state().is_bound_to(
            resolve_calibration_fingerprints(store, verticality_fingerprint=verticality_store.fingerprint())
        )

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


# ─── 迁移 journal 崩溃恢复（issue #1047，ADR 0013 原子性要求） ───


class _CrashBeforeVerticalitySave(VerticalityStore):
    """I/O 故障注入：垂直度落盘前崩溃（journal 必须已先行落盘）。"""

    def save(self, correction, *, reference):
        raise RuntimeError("模拟崩溃：垂直度落盘前")


class _CrashAfterVerticalitySave(VerticalityStore):
    """I/O 故障注入：崩溃点 A——垂直度落盘后、位图更新前（指纹已翻转，旧样本失效）。"""

    def save(self, correction, *, reference):
        super().save(correction, reference=reference)
        raise RuntimeError("模拟崩溃：垂直度落盘后")


class _CrashAfterExperienceSave(PlacementCompensationStore):
    """I/O 故障注入：崩溃点 B——经验落盘后、位图更新前。"""

    def save_state(self, state):
        super().save_state(state)
        raise RuntimeError("模拟崩溃：经验落盘后")


class _CrashAfterHeightSave(PlacementCorrectionStore):
    """I/O 故障注入：崩溃点 C——高度落盘后、审计/journal 清除前。"""

    def save_place_height_offset(self, offset_m):
        super().save_place_height_offset(offset_m)
        raise RuntimeError("模拟崩溃：高度落盘后")


class _CorruptVerticalitySave(VerticalityStore):
    """I/O 故障注入：save 落盘写入与预测不同的四元数（步骤 1 指纹校验失败分支）。"""

    def save(self, correction, *, reference):
        quaternion = correction.quaternion
        tampered = RigidCorrection(
            translation=correction.translation,
            quaternion=(quaternion[0], quaternion[1], quaternion[2], quaternion[3] + 0.01),
        )
        super().save(tampered, reference=reference)


def _assemble_migration_rig(tmp_path):
    """迁移编排前置（同 test_full_migration 的装配）：四 store + ΔT_mean 样本 + 既有经验。"""
    placement_store = PlacementCorrectionStore(calibration_root=tmp_path)
    verticality_store = VerticalityStore(calibration_root=tmp_path)
    compensation_store = PlacementCompensationStore(calibration_root=tmp_path)
    camera_store = _make_camera_store(tmp_path)

    delta_r = _rpy_correction(roll_deg=1.2, pitch_deg=-0.6)
    verticality_store.save(delta_r, reference={"source": "test"})
    old_fingerprints = resolve_calibration_fingerprints(
        camera_store, verticality_fingerprint=verticality_store.fingerprint()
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
    return placement_store, verticality_store, compensation_store, camera_store


def _run_migration(rig):
    placement_store, verticality_store, compensation_store, camera_store = rig
    return run_placement_migration(
        placement_store=placement_store,
        verticality_store=verticality_store,
        compensation_store=compensation_store,
        camera_model_store=camera_store,
    )


class TestJournalRecovery:
    """三步任一崩溃点后重启：按 journal 终态补完——不丢迁移值、不二次叠加。"""

    def _crash_then_recover(self, tmp_path, make_crashing_rig):
        """装配 baseline（完整迁移）与 crash（注入崩溃）两套目录，崩溃后重启补完。

        make_crashing_rig(rig, crash_dir) 返回注入故障 store 的四元组。返回
        (恢复审计, crash rig, baseline 审计, baseline rig)。
        """
        baseline_dir = tmp_path / "baseline"
        baseline_dir.mkdir()
        baseline_rig = _assemble_migration_rig(baseline_dir)
        baseline_audit = _run_migration(baseline_rig)

        crash_dir = tmp_path / "crash"
        crash_dir.mkdir()
        rig = _assemble_migration_rig(crash_dir)
        with pytest.raises(RuntimeError):
            _run_migration(make_crashing_rig(rig, crash_dir))
        placement_store = rig[0]
        assert placement_store.migration_journal_path.exists()  # journal 先行落盘
        journal = json.loads(placement_store.migration_journal_path.read_text(encoding="utf-8"))

        audit = _run_migration(rig)  # 重启：全部真 store
        # 补完路径的代际值逐值锁定 = journal 终态指纹（崩溃恢复不丢代际，issue #1046）
        assert audit["new_fingerprints"] == journal["new_fingerprints"]
        return audit, rig, baseline_audit, baseline_rig

    def _assert_final_states_match(self, rig, baseline_rig):
        """崩溃恢复终态与完整迁移终态一致（覆盖「不丢失、不二次叠加」）。

        layer_fingerprints 跨目录不可比（camera_model 指纹含随机 revision_id），
        绑定正确性在恢复 rig 内以落盘后真值指纹断言——该指纹即 journal 预测值，
        _execute 已在步骤 1 后校验两者一致。
        """
        placement_store, verticality_store, compensation_store, camera_store = rig
        base_placement, base_verticality, base_compensation, _ = baseline_rig
        assert quaternion_angle_deg(
            verticality_store.load().quaternion, base_verticality.load().quaternion
        ) == pytest.approx(0.0, abs=1e-9)
        state = compensation_store.load_state()
        assert state.is_bound_to(
            resolve_calibration_fingerprints(camera_store, verticality_fingerprint=verticality_store.fingerprint())
        )
        baseline_state = base_compensation.load_state()
        assert state.activation_flags() == baseline_state.activation_flags()
        assert state.estimator.yaw_deg == pytest.approx(baseline_state.estimator.yaw_deg, abs=1e-12)
        assert state.estimator.sample_count == baseline_state.estimator.sample_count
        assert state.tool_push_estimator.correction.forward_m == pytest.approx(
            baseline_state.tool_push_estimator.correction.forward_m, abs=1e-12
        )
        assert state.tool_push_estimator.correction.left_m == pytest.approx(
            baseline_state.tool_push_estimator.correction.left_m, abs=1e-12
        )
        assert state.tool_push_estimator.sample_count == baseline_state.tool_push_estimator.sample_count
        assert state.board_anchor == baseline_state.board_anchor
        assert state.board_yaw_offset_deg == pytest.approx(baseline_state.board_yaw_offset_deg, abs=1e-12)
        assert placement_store.load_place_height_offset() == base_placement.load_place_height_offset()

    def test_journal_written_before_first_step(self, tmp_path):
        """步骤 1 落盘前崩溃：journal 已落盘且三步位图全 False（意图先于执行）。"""
        crash_dir = tmp_path / "crash"
        crash_dir.mkdir()
        rig = _assemble_migration_rig(crash_dir)
        placement_store = rig[0]
        with pytest.raises(RuntimeError, match="垂直度落盘前"):
            _run_migration((placement_store, _CrashBeforeVerticalitySave(calibration_root=crash_dir), rig[2], rig[3]))

        journal = json.loads(placement_store.migration_journal_path.read_text(encoding="utf-8"))
        assert journal["steps"] == {"verticality": False, "experience": False, "height": False}
        assert not placement_store.migration_audit_path.exists()

    def test_fingerprint_mismatch_raises_value_error_and_keeps_journal(self, tmp_path):
        """save 落盘四元数与 journal 预测不一致：步骤 1 后指纹校验抛 ValueError，步骤位图不前进。

        经验终态按预测指纹绑定，落盘真值与预测不一致意味着绑定永不生效——守卫把
        静默失效转成响亮启动错误，且不写位图、不清 journal（人工介入前可判定）。
        """
        corrupt_dir = tmp_path / "corrupt"
        corrupt_dir.mkdir()
        rig = _assemble_migration_rig(corrupt_dir)
        placement_store = rig[0]
        with pytest.raises(ValueError, match="垂直度落盘指纹与 journal 预测不一致"):
            _run_migration((placement_store, _CorruptVerticalitySave(calibration_root=corrupt_dir), rig[2], rig[3]))
        journal = json.loads(placement_store.migration_journal_path.read_text(encoding="utf-8"))
        assert journal["steps"] == {"verticality": False, "experience": False, "height": False}
        assert not placement_store.migration_audit_path.exists()

    def test_legacy_journal_without_generation_rejected(self, tmp_path):
        """旧格式 journal（#1250 中途崩溃残留，无 new_fingerprints 字段）在加载阶段被拒绝。

        #1046 后 new_fingerprints 是已迁移代际边界锚点；旧格式 journal 若被恢复会在
        _execute 抛裸 KeyError，这里由 _load_journal 改为可判定的 ValueError。
        """
        crash_dir = tmp_path / "legacy"
        crash_dir.mkdir()
        rig = _assemble_migration_rig(crash_dir)
        placement_store = rig[0]
        legacy_journal = {
            "schema_version": 1,
            "steps": {"verticality": False, "experience": False, "height": False},
            "verticality": {"quaternion": [1.0, 0.0, 0.0, 0.0], "reference": {}},
            "verticality_fingerprint": {"camera": "legacy", "verticality": "legacy"},
            "experience": {"layer_fingerprints": {}},
            "height_offset_m": 0.001,
            "audit": {"plan": {}},
        }
        placement_store.migration_journal_path.write_text(json.dumps(legacy_journal), encoding="utf-8")
        with pytest.raises(ValueError, match="new_fingerprints"):
            _run_migration(rig)

    def test_crash_after_step1_completes_from_journal(self, tmp_path):
        """崩溃点 A：垂直度已落盘（旧样本失效、ΔT_mean 恒等短路无法重算）——journal 补完经验与高度。"""
        audit, rig, baseline_audit, baseline_rig = self._crash_then_recover(
            tmp_path,
            lambda rig, crash_dir: (rig[0], _CrashAfterVerticalitySave(calibration_root=crash_dir), rig[2], rig[3]),
        )
        assert audit is not None
        assert audit["completed_from_journal"] is True
        assert audit["plan"] == baseline_audit["plan"]
        assert not rig[0].migration_journal_path.exists()  # 补完即清 journal
        assert rig[0].migration_audit_path.exists()
        self._assert_final_states_match(rig, baseline_rig)

    def test_crash_after_step2_completes_from_journal(self, tmp_path):
        """崩溃点 B：经验已落盘——journal 只补高度，且经验不被二次叠加。"""
        audit, rig, baseline_audit, baseline_rig = self._crash_then_recover(
            tmp_path,
            lambda rig, crash_dir: (rig[0], rig[1], _CrashAfterExperienceSave(calibration_root=crash_dir), rig[3]),
        )
        assert audit is not None
        assert audit["completed_from_journal"] is True
        assert audit["plan"] == baseline_audit["plan"]
        assert not rig[0].migration_journal_path.exists()
        self._assert_final_states_match(rig, baseline_rig)

    def test_crash_after_step3_completes_audit_only(self, tmp_path):
        """崩溃点 C：三个 owner 均已落盘、仅审计缺失——补完只写审计并清 journal。"""
        audit, rig, baseline_audit, baseline_rig = self._crash_then_recover(
            tmp_path,
            lambda rig, crash_dir: (_CrashAfterHeightSave(calibration_root=crash_dir), rig[1], rig[2], rig[3]),
        )
        assert audit is not None
        assert audit["completed_from_journal"] is True
        assert not rig[0].migration_journal_path.exists()
        assert rig[0].migration_audit_path.exists()
        self._assert_final_states_match(rig, baseline_rig)
