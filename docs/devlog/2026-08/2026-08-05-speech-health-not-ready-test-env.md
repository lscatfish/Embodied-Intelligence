# 2026-08-05 修复 test_health_not_ready 与真实模型环境不一致（issue #241）

## 本次修改了哪些文件

- `tests/speech/test_pc_service_http.py`：`client_no_models` 与 `client` 夹具显式固定 `wakeup_engine="azure"`。
- `src/embodied_agent/speech/pc_service.py`：`_loop_watchdog` 的 `loop_dump_*.txt` 文件名追加 `uuid` 短后缀，消除并行测试下多进程共用同名文件的 Windows 文件占用竞态。

## 新增/变更的功能点

- `/health` 的 keyword 检查按引擎分支：azure 检查 `keyword_model_path` 文件，kws 检查 `kws/` 真实模型目录（sherpa-onnx，issue #234）。
- 本机 .env 已切到 kws 引擎且 `kws/` 下真实模型存在，导致 `client_no_models`（"无模型"语义）下 keyword 仍返回 True，`test_health_not_ready` 断言失败。
- 修复一：夹具固定 azure 引擎，使 keyword 检查走缺失的 `keyword_model_path`（tmp 下不存在），与"无模型"语义一致；`client` 夹具同样固定引擎，行为确定（dummy 文件齐全，keyword=True 不变）。
- 修复二：`_loop_watchdog` dump 文件名由秒级时间戳改为 `时间戳_uuid短后缀`，多个 xdist worker 同一秒启动时不再共用同名文件，teardown unlink 不再因其他进程占用而报 PermissionError。

## 测试结果

- `uv run pytest tests/speech/test_pc_service_http.py`（默认 `-n 6` 并行）连跑两遍：4 passed，无 teardown 错误。
- `uv run pytest tests/speech/test_pc_service_http.py -n0`：4 passed。
- `uv run ruff check src/embodied_agent/speech/pc_service.py tests/speech/test_pc_service_http.py`：通过。

## 遗留问题或下一步计划

- 本修复提交关联 issue #241（Fixes #241）。