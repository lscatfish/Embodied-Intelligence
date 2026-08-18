# issue #394：eligible_stations 收编 detects 过滤与跳过日志

日期：2026-08-14
分支：`feat/issue-394-eligible-stations`（基线 `feat/issue-373-env-atomic-write` @ f3d76c7，worktree 开发）

## 修改文件

- `src/embodied_agent/agent/tasks/assembly_position_prior.py`：`eligible_stations` 新增关键字参数 `detects`（类别过滤）与 `on_skip`（跳过日志回调注入，纯函数保持可纯测不依赖 ctx）；build 注入站位路径改走收编后公共路径；删除 `_first_tray_station`（「取首个槽侧站位」语义并入 detects="tray" + 取首个有效）
- `src/embodied_agent/agent/tasks/visual_search.py`：`_stations` 删除 `station.detects == kind` 列表推导与 `search_skip_station` 日志循环，改调收编后的 `eligible_stations`
- `src/embodied_agent/agent/AGENTS.md`：`eligible_stations` 条目同步新签名语义；站位过滤纪律一句补 detects 过滤与跳过日志回调
- `src/embodied_agent/motion/AGENTS.md`：新增「场合→动作的分工」约定（#372 评审结论：归属 agent 层是有意分工，motion 层只管动作语义与档案，不建议下沉，防重复提议）
- 行为锁测试（tests/agent/test_assembly_position_prior.py、tests/agent/test_visual_search.py）**未动**

## 功能点

- detects 类别过滤逻辑全仓库只剩 `eligible_stations` 一处实现；跳过判定与遍历只有一份
- 日志 action 名与文案零变化：`mapping_skip_station` / `search_skip_station` 仍为各调用方经 `on_skip` 回调注入（action 名是 GUI/测试可见契约，调用方各自保留）

## 行为零变化声明

- visual_search._stations：原「先按 kind 过滤再走 eligible_stations」，现「eligible_stations 内 detects 预过滤」，顺序与结果完全等价
- build 注入路径：原「全量注入站位先校验去重、再取首个槽侧」，现「先按 tray 过滤再校验去重」。差异仅在注入清单混入无效块侧站位或跨类别 20mm 内重复站位的极端情形（生产路径 stations=None 不走此分支；测试锁定场景行为逐条一致）
- 未碰 `_goto_area_obs` 决策树与任何阈值常量（_STATION_DEDUP_M / _MERGE_TOLERANCE_M / _RETRY_DELAY_S 原样）

## 测试结果

- `uv run pytest tests/agent/test_assembly_position_prior.py tests/agent/test_visual_search.py -v`：23 passed（含 TestEligibleStations 全组 4 项断言未动全绿）
- `uv run ruff check` / `ruff format --check`：通过
- 注：本次在独立 worktree（D:\code\ei-394）开发，按主会话约束只跑了两个目标测试文件；全量 `tests/` 待主会话合并前补验

## 遗留问题

- 全量测试套件未在 worktree 验证（避免与主目录 #390 代理的测试进程争资源），合并前需主会话补验 `uv run pytest tests/ -v`
