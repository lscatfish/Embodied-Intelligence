# 2026-08-23 补偿会话插拔化：序列引擎迁移与测试解锁（issue #781）

## 背景

#685 登记 `tests/embodied_agent/calibration/test_compensation_session.py` 48 处生产
`._` 私有断言，随「补偿会话插拔化迁移」同 PR 解锁（规范 §8 锚点 4）。calibration 域
期 3 已把四个标定会话迁到序列引擎；补偿会话是「N 轮自动执行 + 轮间人工摆回」的循环
形态，引擎无需扩展即可承载（自动步/ctx/服务级阶段包裹都有 placement/verticality/
homography 先例）。本次把补偿会话迁到序列引擎（`COMPENSATION_SEQUENCE`），解锁 48
处锁点并新增锚点 2 删步抽检测试。不做项（已登记 #783）未混入。

## 修改文件

- `src/embodied_agent/calibration/compensation/sequence.py`（新建）— 补偿会话序列
  步骤与依赖束：`CompensationStepDeps`（服务回调注入 `bootstrap_board_baseline` /
  `run_round`）、`BoardBaselineStep`（可选开局全板建档，`skippable=True`）、
  `RoundStep`（每轮自动执行，构造 `round_index` 逐轮实例化）、`COMPENSATION_SEQUENCE`
  步骤类元组（序列即数据）。
- `src/embodied_agent/calibration/compensation/session.py` — `start` 构建
  `SequenceRunner((BoardBaselineStep, *[RoundStep 逐轮实例化]))` 并锁外驱动开局建档 +
  首轮；`confirm_reset` 锁外驱动下一轮 RoundStep；新增 `session` 只读属性、
  `prepare_step`/`confirm_step`/`skip_step` 服务方法（不暴露 REST）、`_aggregate`
  （补 `sequence/current/view` 三键）、`_build_sequence`/`_drive_step`；
  `_observe_board_in_session` 提为模块级公开函数 `observe_board_in_session`；
  `_run_round` 改收 ctx 参数；`_teardown`/`dismiss`/`resolve_recovery`/start 回滚
  清理 runner 引用；`__all__` 增 `observe_board_in_session`。
- `src/embodied_agent/calibration/compensation/__init__.py` — 导出
  `COMPENSATION_SEQUENCE`、`observe_board_in_session`。
- `tests/embodied_agent/calibration/test_compensation_session.py` — 48 处解锁（详见
  「新增/变更功能点」）；新增锚点 2 抽检测试 `TestSequenceMinusBoardBaselineStep`。
- `src/embodied_agent/calibration/AGENTS.md` — compensation/session.py 条目补序列
  引擎形态描述、文件地图补 `sequence.py`、新增 sequence.py 条目。
- 本开发日志。

## 新增/变更功能点

1. **序列化**：导出 `COMPENSATION_SEQUENCE` 步骤类元组 `(BoardBaselineStep,
   RoundStep)`；`start` 按 `(BoardBaselineStep, *[RoundStep 逐轮实例化])` 构建
   `SequenceRunner`：
   - `BoardBaselineStep`（可选，`skippable=True`）：开局全板观测建档（原 start 内
     806-807 逻辑 + 建档日志）；删除后回退逐槽首测建档——锚点不足时
     `_try_session_board_follow` 返回 False、`tray_references` 由首测现写，是 ADR
     0013 前的真实缺省回退路径。
   - `RoundStep`（必需）：每轮自动跑 6 块（`_run_round` 逻辑）；自动步由服务锁外
     驱动整轮（不逐块 confirm），逐轮唯一 id `round_1..round_N`（引擎唯一 id 约束）。
   - 游标停在下一 RoundStep 时服务进 WAITING_RESET；`confirm_reset` 放闸驱动下一轮；
     末轮 done 后 `_advance_or_wait` → `_finalize` → COMPLETE。
2. **stage 保持五值生命周期语义**（idle/running/waiting_reset/complete/
   recovery_required），不用游标派生——前端 Vue 五分支消费这些值，零改动；marker 的
   stage 同样写生命周期值（`_persist_marker_sync` 仍写 `session.stage.value`）。
3. **公开面新增（additive）**：
   - `service.session` 只读属性：返回 `CompensationSession` 值对象；
   - `session_view` 经 `_aggregate` 补 `sequence/current/view` 三键（照 verticality
     先例；前端忽略未知键）；
   - `prepare_step`/`confirm_step`/`skip_step` 服务方法（引擎一致性 + 删步抽检用，
     不暴露 REST）；
   - `_observe_board_in_session` 提为模块级公开函数 `observe_board_in_session(...)`
     （照 board/observation.py `observe_board` 单点先例；服务方法保留薄包装）。
4. **行为锁红线逐位保持**：`_cancel_requested` + `_round_finished` 事件协作、
   `cancel` 的 `_round_finished.wait()`、`_advance_or_wait` 的 WAITING_RESET 闸、
   resolve_recovery/dismiss 流程——语义与时序逐位保持；样本记录、报告落盘、锚点随
   经验落盘、`_persist_samples`/`_persist_marker` 行为不变；默认参数、错误文案不变。
5. **测试解锁 48 处逐组映射**：
   - ① 38 处只读：`service._session.samples`×34 / `.session_placed`×2 →
     `service.session.samples` / `service.session.session_placed`；`restarted._session.stage`
     ×2 → `restarted.session_view()["stage"]`；
   - ② 5 处接线：`_wire`/`_make_service`/`harness` 保留 fake 本地引用
     （`robot`/`vision`/`camera_store`）直接接线/传参，不经生产 `._`；
   - ③ 5 处白盒：直接构造 `CompensationSession` 值对象 + 调模块级
     `observe_board_in_session`；
   - 2 处 `vision._exec_rotation`/`vision._board_point` 是测试 fake
     （FakeCompensationVision）自身属性，保留不动；
   - fake 家族沿用 `tests/embodied_agent/agent/step_testkit.py`（跨目录复用，不拆分
     不复制）。
6. **锚点 2 抽检测试**：新增 `test_sequence_minus_board_baseline_runs_unchanged`，
   仿 `test_sequence_minus_tip_step_runs_unchanged`——monkeypatch 删 BoardBaselineStep
   → start → confirm_reset → COMPLETE，断言样本照常采集、报告照常落盘、板跟随退化
   为逐槽建档（序列视图无 board_baseline、tray_references 由首测现写）。

## 测试结果

- `tests/embodied_agent/calibration/test_compensation_session.py`：**59/59 通过**
  （58 存量解锁 + 1 新增删步抽检）。
- gui 路由契约 `tests/embodied_agent/gui/ -k placement_compensation`：**7/7 通过**
  （stage 语义未被动，fake service 锁生命周期值断言原样通过）。
- 全量 `uv run pytest tests/ -v` 与 `ruff check/format src/ tests/`：见交付验证
  （本次迁移范围全绿）。

## 遗留问题

- 不做项登记 #783（`_place_one` 拆协作者、轮循环编排层单点化、`_rng` 入值对象、
  marker 双轨收敛、观测推导提纯、方法/模块函数混居清理、测试文件拆分）留后续。
- 开局建档失败路径行为微调：BoardBaselineStep 现随序列在锁外驱动，失败走 `_abort`
  收尾并包装为 `round_failed`（旧实现残留半启动会话）；此路径原无测试锁定。
