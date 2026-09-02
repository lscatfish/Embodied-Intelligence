# SPDX-License-Identifier: Apache-2.0
"""全板观测域：整板位姿估计纯函数与 M 施加器、全板观测编排单点。"""

from embodied_agent.calibration.board.observation import BoardObservation, observe_board
from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)

__all__ = [
    "BoardObservation",
    "BoardTransform",
    "SlotObservation",
    "estimate_board_transform",
    "observe_board",
]
