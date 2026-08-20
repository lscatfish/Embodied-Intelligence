# 开发日志：runtime_config 启动校验缺失自愈（issue #629）

## 修改文件
- src/embodied_agent/runtime_config.py：prepare_runtime_config 重构——已存在根先逐项补缺（新函数 _restore_missing_defaults，与整包生成收敛为单一实现），补建清单经 logging.warning 警告；新增 _write_default_manifest/_write_default_waypoints；根路径存在但非目录抛错；损坏校验语义不变
- tests/embodied_agent/agent/test_runtime_config.py：原"部分根抛错"锚点测试改为缺项自愈语义（test_partial_root_restores_missing_defaults），新增误删 waypoints.json 补默认+警告、误删 placement_correction 目录补建、根为文件抛错三个测试
- AGENTS.md / src/embodied_agent/AGENTS.md：runtime_config 行为描述同步（本次会话前一步已改）

## 功能点
- 缺失项（文件/目录不存在）启动时自动补默认，已有数据不动，控制台 warning 列出补建清单
- 损坏项（JSON 损坏/schema_version 不支持/相机模型指纹不符）维持抛错
- 现场误删单文件不再需要"删整包重建"（避免颜色标定/单应/垂直度等好数据陪葬）

## 测试结果
- 目标文件 13 passed
- 全量 uv run pytest tests/：1744 passed, 19 skipped

## 遗留问题
- 补默认警告走标准 logging（stderr），prepare_runtime_config 在 cli serve 的 set_default_sink 之前调用，GUI 网页日志暂不显示该警告；如需 GUI 可见需后续把补建清单传递到 GuiServer 日志
