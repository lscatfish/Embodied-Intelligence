# 2026-08-14 任务注册表 + committer 文档修正 + health 探活注入化（issue #398）

母 issue #377 第一块：(a) 任务注册表 + (d) 三个小修。铁律：业务行为零变化。

## 修改文件

- `src/embodied_agent/agent/registry.py`（新增）：`TaskSpec`（name/executing_state/fuzzy_keywords/start_asset/factory）+ `TASK_SPECS`（顺序即 fuzzy 匹配顺序）+ `TASK_SPECS_BY_NAME`
- `src/embodied_agent/agent/orchestrator.py`：三处 task1/task2 特判收编查表——`_EXECUTING_STATES` 由注册表派生、`_on_asr` 意图分支查 `TASK_SPECS_BY_NAME` 启动、`_run_task` 完成标记改 `_done` 集合；`_finish_task` 的 ALL_DONE 判定改「`_done` 覆盖注册表全部 name」；`task1_done`/`task2_done` 布尔退役
- `src/embodied_agent/agent/intent.py`：task1/task2 关键词迁入注册表 `fuzzy_keywords`；stop/reset 保留在本模块且优先级不变（FUZZY_RULES = stop > reset > 注册表任务序）
- `src/embodied_agent/config_committer.py`：docstring 漂移修正——实现是「热应用全成才提交，先换内存再落盘」，旧文档写成「原子写 .env + 换内存」顺序含糊；落盘失败语义明确为「内存新磁盘旧、重启回退」显式抛 ConfigPersistError（纯文档）
- `src/embodied_agent/cli.py`：四个 `_apply_*` 闭包提为模块级 `_build_config_appliers(...)`，serve 内调用
- `src/embodied_agent/health.py`：`SystemHealthMonitor.__init__` 不再收 AgentContext，改收显式探活 callable（`robot_probe`/`vision_probe`/`ai_probe` 无参 async + `speech_connected` 同步）
- `src/embodied_agent/gui/server.py`：`set_orchestrator` 从 ctx 适配注入（lambda 迟绑定，保持原调用点求值语义）
- 测试适配：`tests/agent/test_agent_flow.py` 与 `tests/replay/test_e2e_replay*.py` 的完成标记断言改 `_done` 集合；`tests/gui/test_health_monitor.py` 的 MagicMock 鸭子上下文改 `_Probes` 显式注入（行为断言不动）；`tests/agent/test_config_committer.py` 新增接线锁定用例（appliers 键集合 == `set(_APPLY_ORDER)`）
- 文档同步：`agent/AGENTS.md`（registry.py 入文件地图 + 新任务仪式收敛）、`gui/AGENTS.md` 与 `src/embodied_agent/AGENTS.md`（探活注入、committer 顺序表述）

## 新增/变更的功能点

- 加新任务的仪式收敛为：任务类（继承 BaseTask、设 name）+ `tasks/__init__.py` 导出 + `AgentState` 枚举值 + `TASK_SPECS` 一行；orchestrator/intent 不再各自特判
- 配置热应用接线有测试锁定：少接/多接一个目标即红
- `SystemHealthMonitor` 无 AgentContext 类型依赖

## 测试结果

- `tests/agent/test_agent_flow.py` 26 通过（含 TestOrchestrator 11 用例 + TestFuzzyStopPriority 3 用例行为锁）
- `tests/agent/test_config_committer.py` 14 通过（含新增接线锁定用例）
- `tests/gui/` 215 通过（含 test_health_monitor.py 10 用例、test_service_status.py、test_precheck.py）
- 全量 `uv run pytest tests/ -v` 见 PR 正文

## 遗留问题 / 下一步

- #377 第二块（AgentContext 显式化、orchestrator 事件源转正、AssemblyStepResult 收敛）另立 sub-issue，本票未碰
