# issue 1025：motion/configuration.py assignments.json 顶层非 dict 时 AttributeError 逃逸 MotionConfigurationError 口径

## 背景

`MotionConfigurationRepository._read_document`（`src/embodied_agent/motion/configuration.py`）对 assignments.json 顶层做 `data.get("schema_version")`，但未校验顶层是否为 dict。assignments.json 为合法 JSON 但非对象（`[]` / `42` / `"abc"` / `null`，如现场手工整文件替换/编辑器残留）时抛裸 `AttributeError`，穿透 `MotionConfigurationError` 错误口径：

- 消费链 A（启动期）：`_validate_motion_assignments` 的 `except MotionConfigurationError` 不命中 → `prepare_runtime_config` 无捕获 → 进程以原始 traceback 崩溃，无「运动配置格式无效」文案、无文件路径。
- 消费链 B（GUI）：`GET/PUT /motion/configuration` 的 `except MotionConfigurationError` 分类不命中 → 前端只显示英文 `Internal Server Error`，无任何指向。

## 溯源

- 本处裸 `.get` 自 `_read_document` 诞生起即存在，非本次回归；#581 删除读侧静默迁移后，读侧口径收紧为「schema_version 不匹配显式抛 `MotionConfigurationError`」，顶层非 dict 属该语义漏掉的合法 JSON 非法形态，与 `TestLoadRejectsInvalidDocument` 测试类锁定语义存在缺口。
- 同仓库姊妹实现 `_validate_waypoints`（`点位配置格式无效`）显式 `isinstance(waypoints, dict)` 防护，本处属同一约定两处实现不一致的遗漏，而非设计取舍。
- 附带发现：runtime_config.py `_validate_manifest` 的同类裸 `.get` 已由 issue #1152 修复（`fe4104d4`），并有 `test_invalid_manifest_top_level_non_dict_fails` 锁定，本次不再处理。

## 变更

- `src/embodied_agent/motion/configuration.py::_read_document`：`data.get(...)` 前增加 `isinstance(data, dict)` 前置校验，非 dict 抛 `MotionConfigurationError("运动配置格式无效: {path}")`，与 `_snapshot_from_document` 的 KeyError/TypeError/ValueError 兜底文案（同文件 320 行）及 waypoint 姊妹实现口径一致；不新增 try-except 层、不堆兜底。改动封闭在 owner 模块内，runtime_config 契约、gui/api/motion.py 分类、executor.py 入口零改动。
- `tests/embodied_agent/agent/test_motion_configuration.py`：`TestLoadRejectsInvalidDocument`（#581 回归类）新增 `test_load_rejects_non_dict_top_level`，parametrize 覆盖 `[]` / `42` / `"abc"` / `null` 四种顶层形状，断言 `MotionConfigurationError` 且 match「格式无效」。

## 测试结果

- `tests/embodied_agent/agent/test_motion_configuration.py`：17 passed（含新增 4 参数用例）
- 受影响链路 `tests/embodied_agent/agent/test_runtime_config.py` + `tests/embodied_agent/gui/test_motion_configuration_routes.py`：全部 passed，35 passed 合计
- ruff format / ruff check：通过

## 遗留

- 无。
