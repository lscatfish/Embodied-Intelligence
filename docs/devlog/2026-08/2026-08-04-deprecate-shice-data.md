# 2026-08-04 废弃实测数据目录

## 修改文件清单

- 删除 `实测数据/`（本地未跟踪目录，`.gitignore:298` 已忽略；含 4 个原始压缩包 + `extracted/` 解包 + `backup/`，用户已确认废弃）
- `tools/replay_parser/__init__.py`：docstring 移除对 `实测数据/extracted/` 的路径指引
- `tests/data/pack4_task2/README.md`、`tests/data/pack2_task1/README.md`：来源与「重新生成」改为「原始快照已废弃，以入库测试集为准」
- `docs/replay/pack4-flow-and-diagnosis.md`：事实来源与数据索引表格改为指向入库测试集，原始快照标注已废弃
- `docs/devlog/2026-08/2026-08-01-task1-replay.md`：来源行补充「原始快照已于 2026-08-04 废弃删除」
- 新增本日志

## 功能点

- 废弃 `实测数据/`：目录未跟踪、已被 gitignore，删除不影响版本控制、构建与测试
- 全部写死 `实测数据/...` 路径的引用已同步处理（改指已入库测试集或标注历史归档），不再产生死链
- `tools/replay_parser` 本身只接受 `<data目录>` 参数，无路径依赖；`src/` 零引用

## 测试结果

- 未运行测试（用户明确要求跳过，直接提交 PR）；改动仅涉及文档/注释，无代码逻辑变化

## 遗留问题

- `.gitignore:298` 保留 `实测数据/` 忽略条目（无害，可后续清理）
- `CONTEXT.md:7`、`AGENTS.md:186`、`docs/adr/0001-...:8`、`docs/replay/improvement-plan.md:5,11`、`tools/README.md:29`、`tests/AGENTS.md:19`、`tests/replay/test_replay_parser.py:1` 等处仅作「实测数据包」历史描述、无具体路径，本次未改；如需彻底移除措辞可再处理
