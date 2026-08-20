# 2026-08-20 配置兼容点删除（issue #581/#582/#583）

## 背景

三个删除点来自 #569 全仓库扫描所得的旧版本兼容点，现已被新机制替代、无生产消费者或仅死重，
迁移期已结束，按「少兼容（强制）」规则删除兼容代码与其专属测试（测试与模块同生共死）。

## 修改文件（生产代码）

- `src/embodied_agent/runtime_config.py`
  - `prepare_runtime_config` 删除 `legacy_waypoints`/`legacy_calibration`/`legacy_motion` 三个参数及
    全部旧根一次性迁移逻辑；新根分支不再 `_copy_waypoints`/`_copy_calibration`，waypoints.json 直接写
    `DEFAULT_WAYPOINTS`，`MotionConfigurationRepository.create` 不再传 `legacy=`
  - 删除 `_copy_waypoints`、`_copy_calibration`、`_tree_fingerprints`、`_migrate_observation_stations`、
    `_strip_legacy_waypoints_file` 五个兼容函数
  - 顶部 import 删除 `LegacyMotionProfiles`、`LEGACY_SAMPLE_WAYPOINTS`；模块 docstring 去掉「一次性迁移」
- `src/embodied_agent/agent/tasks/observation_stations.py`
  - 删除 `LEGACY_SAMPLE_WAYPOINTS` 常量及其注释、模块 docstring 相关句、`__all__` 条目
- `src/embodied_agent/motion/configuration.py`
  - 删除 `MotionActionDefinition.legacy_source`/`legacy_fixed` 字段与 `_action` 的 `legacy`/`legacy_fixed`
    参数；`ACTION_CATALOG` 全部 `_action` 调用去掉第 8 个位置参数与 `legacy_fixed="MEDIUM"` 关键字
  - 删除 `LegacyMotionProfiles` dataclass；`_initial_assignments` 简化为默认档案直取；
    `create` 类方法删除 `legacy` 参数；`__all__` 删除 `LegacyMotionProfiles`
  - 删除 `_migrate_if_needed` 动作目录键迁移方法；`load()`/`save()` 直接读文档校验，
    键集与目录不一致时由 `_validate_assignments` 显式抛 `MotionConfigurationError`（该抛就抛）
- `src/embodied_agent/cli.py`
  - import 只保留 `MotionConfigurationRepository`；`prepare_runtime_config()` 无参调用
  - `config.py` 的 `speed_gear_hover/descend/ascend/travel/calibration` 字段保留——`robot/service.py`
    的 `_travel_gear`/`calibration_gear`/MoveSpec 构造仍在消费，属生产配置项非本批兼容点
- `src/embodied_agent/AGENTS.md`、`src/embodied_agent/agent/AGENTS.md`
  - 同步清理 runtime_config「一次性迁移」、observation_stations「LEGACY_SAMPLE_WAYPOINTS」条目

## 修改文件（测试）

- `tests/embodied_agent/agent/test_motion_configuration.py`
  - 删除 `test_load_migrates_document_after_action_catalog_change`、
    `test_load_migration_rejects_invalid_gear_without_writing`、
    `test_load_migration_drops_stale_confirmations`、`test_legacy_profiles_migrate_by_action_semantics`
  - 清理 `json`/`MotionConfigurationError`/`LegacyMotionProfiles` 不再使用的 import
- `tests/embodied_agent/agent/test_runtime_config.py`
  - 删除 `test_missing_runtime_root_migrates_complete_site_configuration`、
    `test_existing_runtime_root_never_reads_legacy_data`、`_legacy_profiles()` 夹具、
    `TestObservationStationsConfig` 的旧根迁移/保留用户点位两个用例
  - 其余 `prepare_runtime_config(...)` 调用去掉 `legacy_motion=` 参数
  - 删除随之失去唯一使用方的 `_write_valid_camera_model`/`_write_valid_color_profile` 夹具及
    `publish_synthetic_model`/`CameraModelStore`/`ColorProfileStore`/`ColorSample`/`LEGACY_SAMPLE_WAYPOINTS`/
    `LegacyMotionProfiles`/`MotionActionId`/`MotionConfigurationRepository` 等 import
- `tests/embodied_agent/agent/test_waypoint.py::test_default_template_has_no_legacy_sampling_stations`
  保留不动（字面量守卫测试，不依赖被删常量）

## 测试结果

- `uv run ruff check src/ tests/`：全部通过
- `uv run ruff format --check` 涉及改动文件：通过
- `uv run pytest tests/embodied_agent/agent/test_motion_configuration.py tests/embodied_agent/agent/test_runtime_config.py tests/embodied_agent/agent/test_waypoint.py -v`：22 passed
- `uv run pytest tests/ -v`：1733 passed, 19 skipped（skip 为既有缺数据守卫，与本批无关）

## 遗留问题或下一步计划

- 无。交付物已由主会话收口（PR 开合、issue 链接/标签）执行

## 评审修复（2026-08-20，Standards 轴 1 major + 2 minor + 1 nit）

### major：load() 显式报错路径补回归（issue #581）

删除 `_migrate_if_needed` 后，`load()` 的非法输入错误路径全仓零覆盖；且实测发现错误详情被
`_snapshot_from_document` 的 `except ValueError` 兜底吞掉——`MotionConfigurationError` 是
`ValueError` 子类，`_validate_assignments` 抛出的 missing/unknown/未知档位详情被重包成
「运动配置格式无效」。修复：

- `src/embodied_agent/motion/configuration.py::_snapshot_from_document` 增加
  `except MotionConfigurationError: raise` 前置分支，保留具体错误详情（该抛就抛）
- `tests/embodied_agent/agent/test_motion_configuration.py` 新增
  `TestLoadRejectsInvalidDocument` 四个用例：missing 键 / unknown 键 / 非法档位（含"不改写文件"
  断言）/ schema_version 不匹配，均断言抛 `MotionConfigurationError` 且匹配报错关键词

### minor：test_runtime_config.py 死 sys.path.insert

删除 `publish_synthetic_model` 导入后，`sys.path.insert(.../vision)` 与注释失去支撑，连同
`import sys`、失效的 `# noqa: E402` 一并清理。

### minor：新根生成内容补最小断言（issue #582）

`test_new_root_generates_observation_stations_default` 增加：waypoints.json 等于
`DEFAULT_WAYPOINTS`；motion_assignments 加载成功且 assignments 全为 ACTION_CATALOG 默认档位。

### nit：stray 文件

`docs/_tmp_aubo_script.txt`（78KB，非本批产物）保持未跟踪、不纳入提交，未删除。

## 评审修复后测试结果

- `uv run ruff check src/ tests/`：全部通过
- `uv run ruff format --check`（改动文件）：通过
- 定向 `test_motion_configuration.py + test_runtime_config.py + test_motion_configuration_routes.py`：26 passed
- 全量 `uv run pytest tests/`：1737 passed, 19 skipped（较修复前 +4，为新增回归用例）
