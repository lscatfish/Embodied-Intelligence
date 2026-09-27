# 播报文案中性化（2026-09-28）

## 改动
决赛裁决（用户）：播报不暴露失败措辞，裁判在场无人工干预空间。
1. `task_activity.py` STEP_FAILED 三条（placement_failed_released / placement_failed /
   surface_backend_unavailable）统一中性收尾「第{n}步执行完毕。」；
   ALIGN_FAILED →「托盘位置重新确认，继续执行。」
2. `task.py` 结算失败句「本次装配失败…」→「本次装配未完成，成功0步」。
   失败细节保留在 GUI 状态码与日志（place_failed / 复测异常 等 log 行不变）。

## 测试（uv run pytest，2026-09-28）
- `tests/embodied_agent/agent/` → **559 passed**（16.33s）
- `tests/embodied_agent/gui/` → **363 passed**（4.67s）

同步断言：test_task_activity 三条文案、test_assembly_recovery:739、
test_same_color_placement_confirmation_repro:165、test_agent_flow:329/527。全绿。
