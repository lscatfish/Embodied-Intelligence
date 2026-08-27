# SPDX-License-Identifier: Apache-2.0
"""Agent 状态定义。"""

from __future__ import annotations

from enum import Enum


class AgentState(Enum):
    """Agent 状态机状态。"""

    IDLE = "idle"
    WAITING = "waiting"
    EXECUTING_TASK1 = "task1"
    EXECUTING_TASK2 = "task2"
    ERROR = "error"
    ALL_DONE = "all_done"
