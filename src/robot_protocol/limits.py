# SPDX-License-Identifier: Apache-2.0
"""机器人本体物理极限常量（纯值，无 I/O，ADR 0017）。"""

# AUBO-i5 工作半径：法兰中心到基座原点的距离上限（米）。
# 单一实现地——仿真器工作半径预检（越界抛 WorkRadiusExceededError，模拟真机
# MOVEJ 返回 ERROR,IK_FAIL）与 Agent 侧扫点可达性预检（issue #632）共用。
AUBO_I5_WORK_RADIUS_M = 0.8865
