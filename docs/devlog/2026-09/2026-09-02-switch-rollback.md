# 2026-09-02 推理位置切换 commit 失败回滚（issue #1071）

## 变更内容

- `src/embodied_agent/gui/ops/speech/location.py::InferenceLocationSwitcher._switch_to_pc`：
  commit 用单点 `try/except` 包裹，commit 异常时回滚停止已 start 的本地语音服务后原样上抛
  （stop 失败仅记 warning 日志提示手动停止，不吞原始异常）。
- 模块 docstring 补充切 PC 端的回滚语义；新增模块级 logger（对齐 `ops/speech/service.py` 既有范式）。

## 问题核实结论

issue 属实：切 PC 端先 start 后 commit，commit 抛 `ConfigPatchError/ConfigApplyError/ConfigPersistError`
时异常直接上浮，已启动的 PC 本地语音服务（进程已起、8765 已绑定、模型已加载）残留——
与「起不来则配置不动」的对称语义（配置不动则服务不该起）相违背。残留服务占端口与内存，
再次切换时 `start()` 返回「已在运行」假成功；`ConfigPersistError` 场景下更形成
「内存指向 PC + SpeechClient 连 PC 服务 + 盒子 speech 服务未停」的混乱半事务状态。
对照 `_switch_to_box`：commit 成功后显式 stop，切 PC 方向此前缺对称补偿。

注意：issue 标题的「音频双活冲突」略有夸大——bridge/speech 同跑已被 `/eai_box/start`
互斥（issue #237）挡住，直接危害是端口/内存占用与状态不一致。

## 设计取舍

- `except Exception` 而非只捕三种 Config 异常：事务补偿语义不依赖失败原因——任何
  commit 未成功都不该留下已启动的服务；`raise` 原样上浮不吞错，非层层兜底。
- 回滚 stop 失败宽松处理（对齐 `_switch_to_box` 的 stop 失败只提示范式），仅记日志。

## 测试

- `tests/embodied_agent/gui/test_speech_location_switch.py`：新增
  `test_pc_commit_error_rolls_back_started_service`（顺序锁 start → commit(失败) → stop，
  配置不动）、`test_pc_commit_error_rollback_stop_failure_still_raises`（stop 失败不吞原始异常）。
- `tests/embodied_agent/gui/test_inference_location.py`：新增路由级
  `test_switch_to_pc_commit_failure_stops_local`（502 + 配置不动 + stop 调用一次）。
- 先证伪后修复：修复前 3 个新测试红（stop "Called 0 times"），修复后绿。

## 测试结果

- 目标文件：29 passed。
- CI 等效门禁（CI 临时关闭，本地兜底）：`ruff format --check` 377 files already formatted；
  `ruff check` All checks passed；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`
  → 1834 passed, 17 skipped（86s）。全绿。

## 遗留问题

无。#1072（sudo 修复）另票处理，未顺带改动。
