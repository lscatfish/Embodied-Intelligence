# SPDX-License-Identifier: Apache-2.0
"""中立底座包 robot_protocol 单元测试（ADR 0017 / #448）。

底座是 Agent 与 Simulator 共用的线路协议原语（位姿值类型 + 姿态数学 + 速度挡位），
语义单点实现、不漂移。本测试直接锁定底座的协议契约：`float()` 序列化指纹格式
（标定层内容指纹对其取 SHA-256，逐位漂移即全量层失效，issue #399）、RPY 往返、
四元数规范与挡位归一化。
"""

from __future__ import annotations

import math

import pytest

from robot_protocol.pose import (
    RobotPose,
    normalize_quaternion,
    quaternion_angle_deg,
    quaternion_inverse,
    quaternion_multiply,
    quaternion_to_rpy,
    rotate_vector,
    rpy_to_quaternion,
)
from robot_protocol.speed import PickPlaceSpeeds, SpeedGear, normalize_speed_gear

# ---------- 序列化与持久化契约 ----------


def test_pose_to_dict_float_wrapping_is_part_of_format():
    """to_dict 全字段 float() 包装（1 → 1.0）：标定层指纹对 repr 取 SHA-256，逐位漂移即失效。"""
    pose = RobotPose(x=1, y=2, z=3, qw=1, qx=0, qy=0, qz=0)
    assert pose.to_dict() == {"x": 1.0, "y": 2.0, "z": 3.0, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0}
    assert isinstance(pose.to_dict()["x"], float)


def test_pose_from_dict_roundtrip():
    pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=0.9, qx=0.1, qy=0.0, qz=0.1)
    assert RobotPose.from_dict(pose.to_dict()) == pose


def test_pose_command_string_roundtrip():
    pose = RobotPose(x=0.1, y=0.2, z=0.3, qw=1.0, qx=0.0, qy=0.0, qz=0.0)
    assert RobotPose.from_command_string(f"POSE,{pose.to_command_args()}") == pose
    with pytest.raises(ValueError):
        RobotPose.from_command_string("0.1,0.2,0.3,1,0,0,0")


# ---------- RPY / 四元数数学 ----------


def test_rpy_roundtrip_z_y_x():
    for roll, pitch, yaw in [(0.0, 0.0, 0.0), (0.3, -0.2, 1.1), (math.pi / 2, 0.0, 0.0), (0.0, 0.0, math.pi)]:
        q = rpy_to_quaternion(roll, pitch, yaw)
        r, p, y = quaternion_to_rpy(q)
        assert (r, p, y) == pytest.approx((roll, pitch, yaw), abs=1e-9)


def test_pose_rx_ry_rz_share_quaternion_to_rpy():
    pose = RobotPose(qw=0.9, qx=0.1, qy=0.2, qz=0.3)
    assert (pose.rx, pose.ry, pose.rz) == pytest.approx(quaternion_to_rpy(pose.quaternion), abs=1e-12)


def test_normalize_quaternion_qw_nonnegative():
    q = normalize_quaternion((0.0, 0.0, 0.0, -1.0))
    assert q[0] >= 0.0
    assert math.isclose(math.sqrt(sum(v * v for v in q)), 1.0)
    with pytest.raises(ValueError):
        normalize_quaternion((0.0, 0.0, 0.0, 0.0))


def test_quaternion_multiply_inverse_identity():
    q = rpy_to_quaternion(0.3, -0.2, 1.1)
    identity = quaternion_multiply(q, quaternion_inverse(q))
    assert quaternion_angle_deg(identity, (1.0, 0.0, 0.0, 0.0)) == pytest.approx(0.0, abs=1e-9)


def test_rotate_vector_x_axis_by_pi_about_z():
    q = rpy_to_quaternion(0.0, 0.0, math.pi)
    assert rotate_vector(q, (1.0, 0.0, 0.0)) == pytest.approx((-1.0, 0.0, 0.0), abs=1e-9)


# ---------- 速度挡位 ----------


def test_speed_gear_normalize():
    assert SpeedGear.FAST.value == "FAST"
    assert normalize_speed_gear(SpeedGear.MEDIUM) == "MEDIUM"
    assert normalize_speed_gear("  slow ") == "SLOW"
    with pytest.raises(ValueError):
        normalize_speed_gear("TURBO")


def test_pick_place_speeds_normalized():
    speeds = PickPlaceSpeeds(hover="slow", descend=SpeedGear.MEDIUM, ascend="FAST")
    normalized = speeds.normalized()
    assert (normalized.hover, normalized.descend, normalized.ascend) == ("SLOW", "MEDIUM", "FAST")
