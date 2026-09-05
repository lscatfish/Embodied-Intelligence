# SPDX-License-Identifier: Apache-2.0
"""tools/acceptance：#1351 固定 bj1-1 人工异常注入与 Debug 证据采集。

纯人工验收工具包（#1341/#1403）：scenarios（场景描述）/ state_waiter（公开事件
等待）/ fault_injectors（仿真面板注入）/ evidence_collector（证据采集）/
report（结构化报告）/ final_debug_flow（人工确认入口）。不进 pytest/CI；
各模块职责与运行保护见 README.md。
"""
