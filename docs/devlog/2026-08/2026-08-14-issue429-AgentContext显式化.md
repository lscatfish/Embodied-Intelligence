# 2026-08-14 issue #429 AgentContext 显式化

## 背景

接手 `docs/handoff/2026-08-14-issue429-已实施两块-剩余AgentContext.md`，完成 issue #429（sub(#377)②）最后一块「AgentContext 显式化」。经 grilling 定案（Q1–Q18 全数决议，定案摘要已评论至 issue #429），约束：任务流程、失败分支、播报文案、状态迁移全部零变化，四行为锁文件断言零改动。

## 修改文件

生产：

- `src/embodied_agent/agent/context.py`
- `src/embodied_agent/agent/registry.py`
- `src/embodied_agent/agent/tasks/scene_task.py`
- `src/embodied_agent/agent/tasks/assembly_task.py`
- `src/embodied_agent/agent/tasks/assembly_step.py`
- `src/embodied_agent/agent/tasks/assembly_position_prior.py`
- `src/embodied_agent/agent/tasks/board_follow.py`
- `src/embodied_agent/agent/tasks/visual_search.py`
- `src/embodied_agent/cli.py`

测试：

- `tests/agent/step_testkit.py`（新增：step 级共享工厂单点，替身只伪造 I/O）
- `tests/agent/test_agent_wiring.py`（新增：装配接线锁 3 条）
- `tests/agent/test_assembly_step_order.py`
- `tests/agent/test_board_follow.py`
- `tests/agent/test_visual_search.py`
- `tests/agent/test_same_color_placement_confirmation_repro.py`
- `tests/agent/test_agent_flow.py`
- `tests/agent/test_speech_parallel.py`
- `tests/agent/test_assembly_position_prior.py`
- `tests/agent/test_mapping_single_station.py`
- `tests/agent/test_vision_service.py`
- `tests/replay/conftest.py`

文档：

- `src/embodied_agent/agent/AGENTS.md`
- 本日志

## 新增/变更功能点

1. **AgentContext 瘦身（issue #429）**：删除 `board_follow`/`visual_search` 两个构造后注入字段与 `check_cancel()` 代理方法；`cancel` 保留唯一 `CancellationGuard`（orchestrator 生命周期用）。`logger` 字段按 grilling 修正保留——它是 `ctx.log()` 的唯一内部消费者，None 静默丢弃语义不变。
2. **深模块构造期窄依赖**：
   - `BoardPoseFollower(robot, vision, workspace)`
   - `VisualSearcher(robot, vision, workspace, log, cancel, *, retry_delay_s=1.0)`；`reobserve_board(..., follower)` 增加显式参数，searcher 不持有裁决方
   - `AssemblyStepExecutor(robot, vision, workspace, log, cancel, *, follower=None, searcher=None)`——6 处 None 检查原地守卫显式参数（未接线旧边界是行为锁，不物理删除）
   - `AssemblyPositionPriorBuilder(robot, vision, workspace, log, cancel)`
   - `AssemblyTaskRunner(ctx, cancel, *, board_follow=None, visual_search=None)`、`SceneRecognitionTask(ctx, cancel)`
3. **取消单点**：21 处 `ctx.check_cancel()` 全部改直调注入守卫 `guard.checkpoint()`（task1 5 处机械替换，任务流程零变化）。
4. **生产装配位置迁移**：cli.py 构造后注入删除；registry 任务工厂保持 `Callable[[AgentContext], BaseTask]` 签名，task2 工厂经 ctx 核心服务构造期显式装配 follower/searcher 传入 Runner（生产恒接线）；Runner 直接构造缺省未接线（旧边界语义保留）。
5. **测试三形态收敛**：删除 `StepCtx`/`_Context` 鸭型替身，共享工厂下沉 `tests/agent/step_testkit.py` 单点；深模块测试直接用生产窄构造签名 + 记录型 I/O 替身；四行为锁文件断言零改动；新增装配接线锁（ctx 无 wiring 字段/check_cancel、工厂共享守卫、task2 全链窄依赖同源）。

## 测试结果

- `uv run pytest tests/agent/ -q`：**632 passed**（原 629 + 新增接线锁 3）
- `uv run pytest tests/ -q`：**1520 passed, 2 skipped**（91.35s，全绿）
- `uv run ruff check src/ tests/`：**All checks passed**
- `uv run ruff format --check`（21 个改动文件）：全部已格式化

## 遗留问题或下一步计划

- 本批成果提交并推送后开 PR：`feat/arch-deepening → building`。
- PR 合并后：关闭 issue #429 与母 issue #377；清理已合并分支与 worktree。
- 现场运行效果由全量测试 + 四行为锁文件 + replay/e2e 冒烟共同锁定；真实机器人回归不在本票范围。
