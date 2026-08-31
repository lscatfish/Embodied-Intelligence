# 2026-08-31 sim 世界操作测试助手收敛 testkit（issue #1143）

## 变更

- 新建 `tests/simulator/sim_world_testkit.py`，作为 tests/simulator 世界操作测试助手的单一实现处：抓取几何常量 `GRIP_Z` / `HOVER_Z` 与流程助手 `_down_pose` / `_descend_to` / `_grip_block` / `_tip_block_side`。
- 收敛前这些助手/常量在 tests/simulator 下 9 个文件逐字复制（issue #1143 票面 4~5 个，复查扩到 7~8 个，另发现 `render/webgl/test_vision_webgl.py` 也是同型副本），任一源头语义调整需同步改多处、漏改即锁漂移。现统一 `from sim_world_testkit import ...`，删除各文件本地副本。
- `_down_pose` 统一为 `rpy_to_quaternion(math.pi, 0.0, yaw)` 带 yaw 参数（消除多处预计算四元数字面量）；`test_robot_server` / `test_motion_executor` / `test_e2e_assembly` / `test_vision_webgl` 原有的 `_DOWN_QUATERNION` / `_DOWN` 字面量直接改用生产常量 `FLANGE_DOWN_QUATERNION`（`simulator.world.spring`）或随 `_down_pose` 一并删除。
- 显式决策：悬停高度统一为 `HOVER_Z = 0.2`（世界模型口径）。`test_robot_server` 原 `_HOVER_Z = 0.12` 是未被断言的中间悬停点，两处不同值无文档化差异、是漂移隐患；统一后断言值不变（终态仍落在 `GRIP_Z`）。
- 只改测试，`src/` 零改动；不删断言、不改期望值、不改场景数值语义。
- 更新 `tests/simulator/AGENTS.md` 与 `tests/AGENTS.md` 的共享 testkit 文件词典。

## 测试

- `uv run ruff check tests/simulator/`、`uv run ruff format tests/simulator/`：通过。
- 7 个受影响文件 147 用例通过；`tests/simulator/` 非 GPU 全量 459 用例通过。
- `test_e2e_assembly.py` / `test_vision_webgl.py` 为 WebGL GPU 串行组（无 Edge/GPU 环境 skipif 守卫），收集与 import 正常，未在本机实跑。

## 遗留

- `tests/embodied_agent/` 下 `test_robot_client.py` / `test_assembly_smoke.py` / `test_task2_linked_flow.py` 仍各有 `_down_pose`（签名各异，agent 侧范围）；本票只涉 tests/simulator，未越界处理。
