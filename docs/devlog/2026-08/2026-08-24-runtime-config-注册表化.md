# 2026-08-24 runtime_config 配置项注册表化（issue #813）

## 功能点

清除顶层骨架 `runtime_config.py` 对 6 个领域模块的反向 import，按规范 §4「显式注册表 +
组合根装配」重构为可插拔配置项：

- **契约**（`src/embodied_agent/runtime_config.py` 新增唯一类型）：
  `RuntimeConfigItem`（frozen dataclass，字段 `key`/`kind`/`create_default`/`validate`），
  `create_default=None` = 只校验不补建（缺失=合法，如未标定相机模型）。`RuntimeConfigPaths`
  纯路径值对象与 `RuntimeConfigError` 不动；manifest 项自持于 runtime_config。
- **描述符归还 owner 模块**（校验/补建逻辑自 runtime_config 搬回，语义逐位保持）：
  - `robot/waypoint.py`：`WAYPOINTS_CONFIG_ITEM`（waypoints.json，create=写
    DEFAULT_WAYPOINTS，validate=JSON dict）
  - `agent/tasks/observation_stations.py`：`OBSERVATION_STATIONS_CONFIG_ITEM`
    （observation_stations.json，create=ObservationStationStore.create，
    validate=原 `_validate_observation_stations` 逻辑）
  - `motion/configuration.py`：`MOTION_ASSIGNMENTS_CONFIG_ITEM`
    （motion/assignments.json，create/validate=MotionConfigurationRepository）
  - `vision/opencv/color_profile.py`：`COLORS_CONFIG_ITEM`（calibration/colors 目录，
    create=补空目录，validate=原 `_validate_colors` 逻辑）
  - `camera/store.py`：`CAMERA_MODEL_CONFIG_ITEM`（calibration/camera_model.json，
    create_default=None，validate=load 指纹校验）
  - `calibration/placement/correction.py`：`PLACEMENT_CORRECTION_CONFIG_ITEM`
    （calibration/placement_correction 目录 + 样本/证据哈希链，validate=原
    `_validate_placement` 逻辑）
  - colors 与 placement_correction 两目录的「缺失补建空目录」语义并入对应描述符。
- **组合根装配**：`cli.py` 新增模块级 `runtime_config_items()`，`serve` 改调
  `prepare_runtime_config(items=runtime_config_items())`。
- **runtime_config.py**：`prepare_runtime_config(*, root=..., items)`，manifest 项并入后
  统一遍历 items 补建/校验；临时目录整包生成 + 失败清理语义不变；六个领域 import 全删
  （`hashlib`/`UUID` 随校验搬回一并清除）。
- **测试**：`tests/embodied_agent/agent/test_runtime_config.py` 现有用例断言逻辑零改动，
  仅装配调用处改走 `_prepare_runtime_config` 包装（内部复用 `cli.runtime_config_items()`
  锁生产接线）；新增 `test_runtime_config_has_no_domain_imports` 依赖方向守护（AST 扫描
  生产文件，口径与验收 grep 一致）。

## 测试结果

- `uv run pytest tests/embodied_agent/agent/test_runtime_config.py -v`：14 passed
- `uv run ruff check src/ tests/`：通过
- 验收 grep
  `grep -n "embodied_agent\.\(agent\|calibration\|camera\|motion\|robot\|vision\|speech\)" src/embodied_agent/runtime_config.py`
  为零
- 全量 `uv run pytest tests/ -v`：见最终结果（全绿）

## 遗留问题或下一步计划

- 错误文案逐位保持：manifest/waypoints 的「现场配置 JSON 无效」沿用历史「报配置根
  （= 文件父目录）」口径，依赖文件布局（waypoints.json/manifest.json 位于根下）；
  若未来配置项键迁入子目录，需同步复核该文案口径。
- 并行另一票的文件面（health.py/config.py/speech/gui）未触碰，交付时以合并基线为准。
