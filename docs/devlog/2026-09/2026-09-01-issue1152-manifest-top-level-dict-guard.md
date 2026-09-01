# issue 1152：manifest.json 顶层非 dict 时裸 AttributeError 逃逸 RuntimeConfigError 口径

## 背景

`_validate_manifest`（`src/embodied_agent/runtime_config.py`）对 manifest.json 顶层做 `manifest.get("schema_version")`，但未校验顶层是否为 dict。manifest.json 为合法 JSON 但非对象（`[]` / `"1"` / `42` / `null`）时抛裸 `AttributeError`，穿透 `RuntimeConfigError` 错误口径，启动链（`prepare_runtime_config` → `cli.serve()`）无捕获直接崩溃，traceback 末端无中文文案、无文件路径。

## 溯源

- 裸 `.get` 从 `_validate_runtime_config`（#813 重构前，`1874e920~1`）就已存在，#813 只是原样搬到 `_validate_manifest`，非回归。
- 同仓库姊妹实现 `_validate_waypoints`（`点位配置格式无效`）与 `_validate_observation_stations`（`观测站位配置格式无效`）均显式 `isinstance(dict)` 防护；motion 侧 `_read_document` 同类裸 `.get` 由 #1025 另票追踪。
- 与 #629「损坏维持抛错」口径一致：manifest 损坏属「格式无效」而非缺失，应报 `RuntimeConfigError` 而非自愈。

## 变更

- `runtime_config.py::_validate_manifest`：`manifest.get(...)` 前增加 `isinstance(manifest, dict)` 校验，非 dict 抛 `RuntimeConfigError("现场配置格式无效: {path}")`，与 waypoint / observation_stations 口径一致。
- `tests/embodied_agent/agent/test_runtime_config.py`：新增 `test_invalid_manifest_top_level_non_dict_fails`，覆盖 `[]` / `"1"` / `42` / `null` 四种形态，断言 `RuntimeConfigError`。

## 测试结果

- `tests/embodied_agent/agent/test_runtime_config.py`：15 passed
- `tests/embodied_agent/agent/` 全量：408 passed，无回归
- ruff format / ruff check：通过

## 遗留

- #1025（motion `_read_document` 同类裸 `.get`）仍待处理，可参照本票同样式修复。
