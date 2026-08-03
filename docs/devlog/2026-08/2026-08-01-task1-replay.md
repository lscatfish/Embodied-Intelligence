# 2026-08-01 任务 1 纳入回放：pack2_task1 测试集 + e2e 场景识别回放（issue #191）

## 修改文件清单

- `tests/data/pack2_task1/`（新增测试集：`photos/`、`timeline.json`、`waypoints.json`、`calibration/`、`README.md`）
- `tests/replay/test_pack2_task1_dataset.py`（新增，完整性守护）
- `tests/replay/test_e2e_replay_task1.py`（新增，e2e 回放）

`src/`、`tools/` 零改动（回放管线在 #173~#176 已建成，本票纯数据 + 测试）。

## 功能点

### pack2_task1 测试集（精剪）

- 来源：`实测数据/extracted/pack2-no-thinking/`（原始快照已于 2026-08-04 废弃删除，保留物即本测试集；2026-08-01 11:09:19~11:15:15），该包同次运行先任务 1 后任务 2，本集只精剪**任务 1 时段**（原时间线下标 526 wakeup"开始执行任务一" ~ 612 go_home 完成，11:10:56~11:11:35）。
- 内容：87 条日志事件（下标已按裁剪后事件流重映射，`capture_event_idx`/`referenced_by` 同步减偏移）；1 张任务卡照片（scene_obs 点位，任务 1 全程唯一一次 CAPTURE）；11 个点位原样保留；标定四要素格局对齐 pack4_task2（colors 2 份 + homography 3 层，任务 1 不跑检测，随包保留）。
- 守护测试 7 条：四要素齐全、索引照片存在、无散兵照片、点位/CAPTURE 关联、重映射后 capture_event_idx 仍指向 CAPTURE 事件、任务 1 关键事件（task1_start/analyze_scene/scene）在位且不含 task2_start、scene_obs/home 点位可用。

### 任务 1 e2e 回放

- 结构照 `test_e2e_replay.py`（任务 2）组栈：VM 冒烟（opencv 模式 + 回放池 1 张照片）+ aubo 冒烟（初始位姿 = 测试集 home）+ 真实 VisionService/RobotService/orchestrator + 真实 LM Studio（离线整文件跳过）。
- 文本注入"开始任务一"→ judge_intent（真实 AI）→ SceneRecognitionTask：scene_obs 拍照 → analyze_scene → 播报 → 回原点。
- 断言集：task1_done；恰好一次 speak 即场景描述（长度 ≥8）；回放池 1 张照片全消费（pool_index==1）；aubo 指令日志 LIGHT_ON/LIGHT_OFF/HOME 各 1 次且无 GRIP；证据落盘 taskcard1_*、ai_raw_scene_*、report_task1_*；报告 success=True 且 description 与播报文本一致。

## 测试结果

- `tests/replay/test_pack2_task1_dataset.py`：**7 passed**。
- `tests/replay/test_e2e_replay_task1.py`：**1 passed（40.78s）**（真实 LM Studio：intent + analyze_scene；豁免仓规 5s 上限，marker 放宽到 120s）。
- `tests/replay/` 全量回归：**33 passed（63.19s）**。
- `ruff check` / `ruff format --check`：通过。

## 遇到的坑

1. pack2 的 `analyze_scene` 日志载荷在源日志里就被截断（`00_20260801...`），解析器的 `referenced_by` 关联不到照片文件名，保持空表与原解析输出一致，不手工补。
2. 裁剪事件流后 `capture_event_idx` 必须重映射（原下标减段首 526），守护测试里加了一条"idx 必须指向 CAPTURE 事件"防回归。

## 遗留问题

无。任务 1 数据已齐并纳入回放；后续包若补更清晰的任务 1 运行可按 README 口径重新生成。
