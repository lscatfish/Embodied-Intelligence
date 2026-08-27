# 架构 #933：assembly_* 前缀簇收编 agent/tasks/assembly/ 域子包

母票：架构提升计划（agent 模块目录收编与去重）。本票为纯位置迁移，零行为变更。

## 功能点

`agent/tasks/` 顶层 3 个 `assembly_*` 前缀文件（任务二装配域拍平在任务包顶层）收编为
`agent/tasks/assembly/` 域子包，tasks/ 顶层只剩通用件：

```text
before:
  agent/tasks/
    assembly_task.py            # AssemblyTaskRunner（任务二编排）
    assembly_step.py            # AssemblyStepExecutor（单步装配深模块）
    assembly_position_prior.py  # AssemblyPositionPriorBuilder / MappingStation / eligible_stations

after:
  agent/tasks/
    base.py / task_activity.py / scene_task.py / board_follow.py / visual_search.py / observation_stations.py / __init__.py
    assembly/
      __init__.py   # SPDX 头 + 一行中文 docstring，零 re-export（零转发层）
      task.py       # 原 assembly_task.py
      step.py       # 原 assembly_step.py
      prior.py      # 原 assembly_position_prior.py
```

- `git mv` 三文件（历史保留），仅改 import 路径，零函数签名/逻辑/行为变更。
- `tasks/__init__.py` 仍导出 `AssemblyTaskRunner`（registry.py 既有消费面，`__all__` 不变，
  registry 零改动）。
- tasks 顶层兄弟模块（observation_stations/visual_search/board_follow）import
  `tasks.assembly.prior` 是唯一运行时反向边；assembly/ 子包零 registry 引用，对 tasks 顶层
  的运行时依赖仅限 `base`/`task_activity`（基类继承，迁移前既有），兄弟模块仅
  TYPE_CHECKING 引用——运行时无环，防循环 import 纪律内核不变。
- 同 commit 更新 `src/embodied_agent/agent/AGENTS.md` 文件地图（三条合并为域子包条目组）
  与「注意事项」措辞。

## 测试结果

- `uv run ruff format src/ tests/` / `uv run ruff check src/ tests/`：通过。
- 残留扫描 `grep -rn "tasks.assembly_task|tasks.assembly_step|tasks.assembly_position_prior"
  src/ tests/ tools/`：零残留。
- 全量 `uv run pytest tests/ -v`：2043 passed, 21 skipped, 1 failed——唯一失败为票外既有偶发
  `e2e/test_task2_linked_flow.py::TestAllDoneRound::test_task1_then_task2_reaches_all_done@webgl_gpu`
  （全量并发负载下 60s 超时，单跑 14.17s 通过，与本票无关）。
- 验收子集 `uv run pytest tests/embodied_agent/agent/ tests/embodied_agent/gui/ -v`：
  726 passed 全绿。

## 遗留问题

- 无。测试文件名 `test_assembly_*.py` 按 tests/AGENTS.md 现有形态保留不改名。
