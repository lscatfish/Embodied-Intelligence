# 2026-08-01 replay_parser v1（issue #171）

## 修改文件清单

- `tools/replay_parser/__init__.py`
- `tools/replay_parser/parser.py`
- `tools/replay_parser/main.py`
- `tests/replay/__init__.py`
- `tests/replay/test_replay_parser.py`
- `tools/README.md`（工具清单新增 replay_parser 条目）
- `AGENTS.md`（`tools/` 小节补充说明）
- `tests/AGENTS.md`（子目录地图新增 `replay/` 行）

## 功能点

新增 `tools/replay_parser/` 独立工具包（stdlib 实现，不 import `src/`）：

1. **快照 → 结构化时间线**：输入解压后的运行时 `data/` 快照目录，自动选择 `logs/` 下 `YYYYMMDD_HHMMSS.log` 形式的主日志（多个取最新），将 JSONL 日志解析为有序事件列表。
2. **照片 ↔ CAPTURE ↔ 点位关联**：
   - 照片时间戳从 `real/00_YYYYMMDDHHMMSSfff.jpg` 文件名解析；
   - 每张照片贪心配对窗口内（≤10s）最近的未占用 `vm/send_raw 'CAPTURE'` 事件；
   - 点位沿时间传播，取 CAPTURE 之前最近一次 `robot/goto_waypoint` 的点位名。
3. **标定盘点**：扫描 `calibration/colors/` 与 `calibration/homography/`，把标定文件相对路径写入时间线，便于后续与照片/点位做上下文关联。
4. **空洞报告**：对不上的照片、无落地照片的 CAPTURE、不符合命名约定的 `real/` jpg 均计入 `gaps`，避免静默丢失。
5. **CLI 输出**：`uv run python tools/replay_parser/main.py <data目录> [-o 输出路径]`，默认输出 `<data目录>/../timeline.json`。

## 测试结果

- `tests/replay/test_replay_parser.py`：**12 passed**（合成快照 fixture，覆盖主日志选择、事件解析、照片关联、点位提取、空洞报告、timeline.json 结构、缺主日志报错、标定盘点、非约定照片名等）。
- 全量测试：`uv run pytest tests/ -v` → **809 passed, 8 skipped**。
- 真实第 4 包实测：57/57 照片匹配到 CAPTURE，0 空洞。

## 遗留问题

1. 真实第 4 包开头有 2 张色彩标定采样照，其前置没有 `goto_waypoint` 点位记录，时间线中点位标为 `'?'`，不影响匹配本身。
2. 物理照片树精剪（哪些照片应进入后续训练/评测）是 issue #173 的范围，解析器只负责索引，不复制或删除照片。
3. 解析器对其它 3 个真实数据包的泛化验证在 issue #172 跟进。
