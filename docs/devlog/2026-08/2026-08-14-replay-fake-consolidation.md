# 2026-08-14 replay fake 收编 + 栈可重置性验证（issue #361，阶段 4）

## 修改文件

- `tests/replay/conftest.py`（新建）：`_FakeCompensation`/`ReplaySpeech` 各收编为全仓唯一定义；
  统一版 `build_replay_stack`（pack2/pack4 通吃）；三个 fixture（`replay_stack`/`task1_stack`/`search_stack`）；
  数据集常量（`DATASET`/`TASK1_DATASET`/`EXPECTED_PLACED`/`EXPECTED_CAPTURES`/`TASK1_EXPECTED_CAPTURES`/`SEARCH_EXPECTED_CAPTURES`）
  与池装载私有 helper（`_dedup_skipped_waypoints`/`_reordered_capture_order`/`_search_dataset`）集中一处。
- `tests/replay/test_e2e_replay.py`：删除 fake 复刻、栈构建与 fixture（320 行 → 92 行），改引用 conftest 提供物；断言逐条不变。
- `tests/replay/test_e2e_replay_task1.py`：删除独立复刻的栈构建与 fake（259 行 → 88 行），fixture 换用 `task1_stack`；断言逐条不变。
- `tests/replay/test_e2e_replay_search.py`：消除 sys.path hack 的 `from test_e2e_replay import ...`，改引用 conftest；
  `_search_dataset` 移入 conftest；断言逐条不变。

## 新增/变更的功能点

1. fake 收编（必做项）：`_FakeCompensation`/`ReplaySpeech` 全仓各剩一份（grep 验证），落 `tests/replay/conftest.py`。
   选「直接定义类 + 测试模块经包路径 `from replay.conftest import ...` 引用」而非 fixture 工厂：
   两个 fake 只在 `build_replay_stack` 内部消费，测试方法无需接触；常量为 collection 期 skipif 所需，
   fixture 无法覆盖，故直接 import（已用探针实验验证 pytest prepend 模式下包内 conftest 可 import）。
2. task1 栈构建与 e2e 统一为一份：统一走 `HomographyCatalog.publish` 发布 schema v2 测试层。
   语义差异（已在 PR 说明）：旧 task1 直读旧层目录实际装载 0 层（`_read_layer` 要求 schema_version 字段，
   旧 JSON 返回 None），统一后真实装载 3 层；任务 1 全程不跑检测，流程与断言不受影响（实测全绿佐证）。
   统一后 task1 栈也接 `BoardPoseFollower`/`VisualSearcher`（两者构造仅持有 ctx 无副作用，对齐 cli.serve 生产装配）；
   `capture_positions` AppConfig 默认即 3，统一显式赋值对 task1 零变化。
3. 栈可重置性验证结论：**不共享，退回 function 级**。证据：
   - 三个 e2e 文件各只有 1 个用例 → module 级共享相对 function 级在同 worker 内零收益；
   - 三测回放池内容互异（pack4 重剪 20 张 / pack2 单张 / search 合成 24 张），跨用例共享必须
     `commit_replay_pool` 重载池（65MB 全量 read_bytes 即栈构建成本主体），共享省不下钱；
   - 每测改写状态清单：vm_server.pool_index/custom_pool、arm_state.pose/command_log（可洗）、
     workspace（`reset_game` 可洗）、ReplaySpeech.spoken/files（可清）、EvidenceStore 目录（跨用例互见）、
     Announcer._queue/_worker（绑事件循环，无重置 API）——可洗项与不可洗项混杂，重置面过大。
4. 数据常量集中：池消费数断言基准与 fixture 装载校验同源，集中 conftest 避免两处漂移。

## 测试结果

- 基线（改造前）：`uv run pytest tests/replay -v --durations=20` → 40 passed / 65.32s
  （e2e 32.20s+1.40s setup、search 27.73s+0.18s、task1 11.61s+1.35s，LM Studio 在线真实跑通）
- 改造后：同命令 → 40 passed / 65.85s（e2e 31.87s+1.42s、search 27.71s+0.17s、task1 11.33s+1.42s）
  ——耗时持平，符合本阶段「消重复优先于提速」定位
- 栈未共享，无需正序/反序无污染验证（spec 规定仅共享落地时才需要）
- `uv run ruff check/format tests/replay/` 全过；全量 `uv run pytest tests/ -q` 无回归

## 遗留问题或下一步计划

- `test_smoke_replay.py` 仍持有一份 tools sys.path/vm_smoke 加载 bootstrap（与 conftest 同源但非 fake 复刻）；
  本阶段 spec 范围仅三个 e2e 文件，未动。
- 阶段 5（sleep 事件同步化）待开工单。
