# SPDX-License-Identifier: Apache-2.0
"""robot_protocol.pose 姿态数学直测：四元数→旋转矩阵原语（issue #526 搬移落点）。

已知值断言（单位四元数、三轴 +90°）+ 与既有原语 rotate_vector 的一致性互证；
矩阵约定：基系向量 = R @ 局部系向量（与 pose.rotate_vector 同一约定）。
"""

import math

import numpy as np
import pytest

from robot_protocol.pose import normalize_quaternion, quaternion_to_rotation_matrix, rotate_vector

HALF = math.sqrt(0.5)


@pytest.mark.parametrize(
    ("quaternion", "expected"),
    [
        ((1.0, 0.0, 0.0, 0.0), np.eye(3)),
        ((HALF, 0.0, 0.0, HALF), np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])),
        ((HALF, HALF, 0.0, 0.0), np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])),
        ((HALF, 0.0, HALF, 0.0), np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])),
    ],
)
def test_quaternion_to_rotation_matrix_known_values(quaternion, expected):
    np.testing.assert_allclose(quaternion_to_rotation_matrix(*quaternion), expected, atol=1e-12)


def test_quaternion_to_rotation_matrix_matches_rotate_vector():
    raw = (0.9, 0.1, 0.2, 0.3)  # 非单位：rotate_vector 内部归一；矩阵原语约定单位输入
    vector = (0.3, -0.4, 0.5)
    matrix = quaternion_to_rotation_matrix(*normalize_quaternion(raw))
    np.testing.assert_allclose(matrix @ np.asarray(vector), np.asarray(rotate_vector(raw, vector)), atol=1e-12)
