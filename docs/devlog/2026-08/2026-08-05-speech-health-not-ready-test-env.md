# 2026-08-05 修复 test_health_not_ready 与真实模型环境不一致（issue #241）

## 本次修改了哪些文件

- `tests/speech/test_pc_service_http.py`：`client_no_models` 与 `client` 夹具显式固定 `wakeup_engine="azure"`。

## 新增/变更的功能点

- `/health` 的 keyword 检查按引擎分支：azure 检查 `keyword_model_path` 文件，kws 检查 `kws/` 真实模型目录（sherpa-onnx，issue #234）。
- 本机 .env 已切到 kws 引擎且 `kws/` 下真实模型存在，导致 `client_no_models`（"无模型"语义）下 keyword 仍返回 True，`test_health_not_ready` 断言失败。
- 修复：夹具固定 azure 引擎，使 keyword 检查走缺失的 `keyword_model_path`（tmp 下不存在），与"无模型"语义一致；`client` 夹具同样固定引擎，行为确定（dummy 文件齐全，keyword=True 不变）。

## 测试结果

- `uv run pytest tests/speech/test_pc_service_http.py -n0`：4 passed。
- 默认 `-n 6` 并行下暴露既有 teardown 竞态：`_loop_watchdog` 的 `loop_dump_*.txt` 文件名为秒级精度，多个 worker 同一秒启动时共用同名文件，Windows 下 unlink 报 PermissionError（与本次修复无关，speech 生产代码未改动）。

## 遗留问题或下一步计划

- 建议单独处理 `_loop_watchdog` dump 文件名唯一性（加进程号或高精度时间戳），消除并行测试 teardown 的文件占用竞态。
- 本修复提交关联 issue #241（Fixes #241）。