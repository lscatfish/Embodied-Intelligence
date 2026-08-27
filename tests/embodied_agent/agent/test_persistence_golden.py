# SPDX-License-Identifier: Apache-2.0
"""持久化 golden 字节级锁定（issue #399）：放置校正样本与补偿会话 samples.json。

fixture 由收编前代码生成（tests/agent/fixtures/*.json）；本文件用相同输入经当前公开
接口重放，断言：读取逐字段相等、重写输出字节相等。任何序列化漂移（含 float repr、
键出现语义）都会在此变红。
"""

from __future__ import annotations

import json
from pathlib import Path

from embodied_agent.atomic_io import write_json
from embodied_agent.calibration.compensation.models import (
    ActualMeasurement,
    CommandedTarget,
    CompensationSample,
    ExecutedPlacement,
    PlacementDeviation,
    ToolPushIncrement,
    YawChain,
)
from embodied_agent.calibration.placement.correction import PlacementCorrectionStore, PlacementSample
from robot_protocol.compensation_math import RigidCorrection
from robot_protocol.pose import RobotPose, normalize_quaternion

FIXTURES = Path(__file__).parent / "fixtures"


def _golden_placement_sample() -> PlacementSample:
    return PlacementSample(
        id="11111111-2222-4333-8444-555555555555",
        timestamp="2026-08-01T10:00:00+08:00",
        block_color="RED",
        tray_color="BLUE",
        layer_fingerprints={"source": "aaa", "tray_floor": "bbb", "tray_block_top": "ccc", "verticality": "ddd"},
        raw_pose=RobotPose(x=0.4, y=-0.1, z=0.2, qw=1.0, qx=0.0, qy=0.0, qz=0.0),
        approach_pose=RobotPose(x=0.401, y=-0.099, z=0.25, qw=1.0, qx=0.0, qy=0.0, qz=0.0),
        actual_pose=RobotPose(x=0.4012, y=-0.0988, z=0.2005, qw=0.9999, qx=0.001, qy=-0.001, qz=0.0141),
        correction=RigidCorrection((0.0012, -0.0008, 0.0005), normalize_quaternion((0.9999, 0.001, -0.001, 0.0141))),
        abnormal=False,
        active=True,
        forced=False,
        evidence={"block_image": "r01.jpg", "notes": "中文备注"},
    )


class TestPlacementSampleGolden:
    def test_rewrite_matches_golden_bytes(self, tmp_path):
        store = PlacementCorrectionStore(tmp_path)
        sample = _golden_placement_sample()

        store.save_sample(sample)

        written = (tmp_path / "placement_correction" / "samples" / f"{sample.id}.json").read_bytes()
        assert written == (FIXTURES / "placement_sample_golden.json").read_bytes()

    def test_golden_sample_loads_field_equal(self, tmp_path):
        store = PlacementCorrectionStore(tmp_path)
        store.samples_dir.mkdir(parents=True)
        golden = (FIXTURES / "placement_sample_golden.json").read_bytes()
        (store.samples_dir / "11111111-2222-4333-8444-555555555555.json").write_bytes(golden)

        loaded = store.load_samples()

        assert loaded == [_golden_placement_sample()]
        # 读回后重写仍字节相等（拆装往返无漂移）
        assert json.loads(golden.decode("utf-8")) == loaded[0].to_dict()


_POSE_FULL = RobotPose(x=0.4, y=-0.1, z=0.2, qw=0.7071, qx=0.0, qy=0.0, qz=0.7071)
_POSE_EXECUTED = RobotPose(x=0.4, y=-0.1, z=0.2, qw=0.6979, qx=0.0, qy=0.0, qz=0.7162)


def _golden_compensation_samples() -> list[CompensationSample]:
    return [
        # 学习模式全字段成功样本
        CompensationSample(
            round=1,
            block_color="RED",
            tray_color="BLUE",
            tray_key="T_BLUE",
            mode="learn",
            status="ok",
            timestamp="2026-08-01T10:00:01",
            pick_angle_deg=12.5,
            image="r01_RED_into_BLUE.jpg",
            tray_angle_deg=0.5,
            commanded=CommandedTarget(x_mm=400.0, y_mm=-100.0, z_mm=200.0, yaw_deg=45.0, pose=_POSE_FULL),
            executed=ExecutedPlacement(yaw_deg=46.5, pose=_POSE_EXECUTED),
            actual=ActualMeasurement(x_mm=400.24, y_mm=-99.88, z_mm=None, yaw_deg=12.9),
            deviation=PlacementDeviation(
                dx_mm=0.24, dy_mm=0.12, magnitude_mm=0.2683, yaw_err_deg=-1.4, transport_rotation_deg=0.4
            ),
            yaw_chain=YawChain(
                pick_angle_deg=12.5,
                commanded_place_yaw_deg=45.0,
                executed_place_yaw_deg=46.5,
                recheck_angle_deg=12.9,
                tray_angle_deg=0.5,
            ),
            accepted=True,
            tool_push_increment=ToolPushIncrement(heading_deg=46.5, forward_mm=-0.12, left_mm=0.24),
            yaw_status="learned",
        ),
        # 早失败样本（目标区未检出托盘）：只有基础键 + 失败键
        CompensationSample(
            round=1,
            block_color="GREEN",
            tray_color="YELLOW",
            tray_key="T_YELLOW",
            mode="learn",
            status="failed",
            timestamp="2026-08-01T10:00:02",
            fail_reason="目标区未检出 YELLOW 托盘",
            fail_code="tray_not_found",
            accepted=False,
        ),
        # 晚失败样本（复检消歧失败）：含 pick_angle_deg + image
        CompensationSample(
            round=1,
            block_color="ORANGE",
            tray_color="PURPLE",
            tray_key="T_PURPLE",
            mode="learn",
            status="failed",
            timestamp="2026-08-01T10:00:03",
            pick_angle_deg=-30.0,
            image="r01_ORANGE_into_PURPLE.jpg",
            fail_reason="复检消歧失败（双帧皆空）",
            fail_code="recheck_missed",
            accepted=False,
        ),
        # 验证模式成功样本：accepted=False，无 tool_push_increment/yaw_status
        CompensationSample(
            round=2,
            block_color="BLUE",
            tray_color="GREEN",
            tray_key="T_GREEN",
            mode="verify",
            status="ok",
            timestamp="2026-08-01T10:00:04",
            pick_angle_deg=88.0,
            image="r02_BLUE_into_GREEN.jpg",
            tray_angle_deg=-1.0,
            commanded=CommandedTarget(x_mm=320.0, y_mm=100.0, z_mm=200.0, yaw_deg=-44.0, pose=_POSE_FULL),
            executed=ExecutedPlacement(yaw_deg=-43.9, pose=_POSE_FULL),
            actual=ActualMeasurement(x_mm=320.1, y_mm=99.9, z_mm=5.0, yaw_deg=87.2),
            deviation=PlacementDeviation(
                dx_mm=0.1, dy_mm=-0.1, magnitude_mm=0.1414, yaw_err_deg=0.2, transport_rotation_deg=-0.8
            ),
            yaw_chain=YawChain(
                pick_angle_deg=88.0,
                commanded_place_yaw_deg=-44.0,
                executed_place_yaw_deg=-43.9,
                recheck_angle_deg=87.2,
                tray_angle_deg=-1.0,
            ),
            accepted=False,
        ),
    ]


class TestCompensationSamplesGolden:
    """samples.json 字节级锁定：学习全字段/早失败/晚失败/验证四分支键集合。"""

    def test_rewrite_matches_golden_bytes(self, tmp_path):
        payload = {
            "version": 1,
            "mode": "learn",
            "rounds": 2,
            "block_colors": ["RED", "GREEN", "ORANGE"],
            "tray_colors": ["BLUE", "YELLOW", "PURPLE"],
            "round_mappings": [{"RED": "BLUE", "GREEN": "YELLOW", "ORANGE": "PURPLE"}],
            "samples": [sample.to_dict() for sample in _golden_compensation_samples()],
        }
        target = tmp_path / "samples.json"

        write_json(target, payload)

        assert target.read_bytes() == (FIXTURES / "compensation_samples_golden.json").read_bytes()

    def test_golden_samples_roundtrip_field_equal(self):
        golden = json.loads((FIXTURES / "compensation_samples_golden.json").read_text(encoding="utf-8"))

        for sample_dict in golden["samples"]:
            restored = CompensationSample.from_dict(sample_dict)
            # 拆装往返逐字段相等（含可选键出现语义：None 键不落盘、不回填）
            assert restored.to_dict() == sample_dict
