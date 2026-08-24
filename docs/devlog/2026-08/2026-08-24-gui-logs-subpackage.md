# 2026-08-24 gui/log_* 五件收编 logs/ 子包（#838）

## 背景

`gui/` 顶层平铺五件日志模块（logger/log_reader/log_ingest/log_tail/log_visibility），
职责内聚为日志一条线，收编进 `gui/logs/` 子包，对齐 vision/calibration
「消费方直连子模块路径、零转发层」先例。

## 新增/变更的功能点

### 1. 五件去前缀迁入 `gui/logs/` 子包（git mv 保留历史）

| 旧路径 | 新路径 |
|--------|--------|
| `gui/logger.py` | `gui/logs/logger.py` |
| `gui/log_reader.py` | `gui/logs/reader.py` |
| `gui/log_ingest.py` | `gui/logs/ingest.py` |
| `gui/log_tail.py` | `gui/logs/tail.py` |
| `gui/log_visibility.py` | `gui/logs/visibility.py` |

新增 `gui/logs/__init__.py`：仅 docstring，不导出符号（零转发层）。

### 2. 函数级改动（唯一语义变化 = 私有函数公开化）

- `logs/reader.py`：`_downgrade_heartbeat` 公开化改名 `downgrade_heartbeat`
  （定义 + 文件内 3 处调用同步改名）。
- `logs/ingest.py`：import 改
  `from embodied_agent.gui.logs.reader import downgrade_heartbeat, normalize_entry`，
  调用点同步改名（清除生产代码唯一的私有跨文件 import）。
- `logs/tail.py`：import 改 `from embodied_agent.gui.logs.reader import normalize_line`。
- `logs/visibility.py`：docstring 中 `log_reader` 文件名引用改指 `logs/reader`。

### 3. 消费方路径更新（纯 import/patch 路径，断言一字未动）

生产代码：`gui/server.py`（三行 import）、`gui/api/media.py`
（`from embodied_agent.gui import log_reader` → `from embodied_agent.gui.logs import
reader as log_reader`，保留局部名）、`cli.py::serve`（`LogIngestServer`/`FileLogTail`
两行 import）。

测试代码：`test_log_heartbeat.py`、`test_log_ingest_timestamp.py`、`test_log_viewer.py`
（含 `test_ingest_start_finally_closes_handle` 的 monkeypatch 字符串
`"embodied_agent.gui.log_ingest.serve"` → `"embodied_agent.gui.logs.ingest.serve"`，
计划未列出、属必须同步的模块路径字符串）、`test_log_visibility.py`
（import + 三处 `time.monotonic` monkeypatch 字符串）、
`tests/embodied_agent/infra/test_logging.py`。

不受影响（核实未动）：全部 `gui.logger.log(...)` 调用点（`GuiServer.logger` 公开
属性名不变）、`test_motion_control_routes.py` 的 `gui.logger = MagicMock()`。

### 4. 文档同步

- `gui/AGENTS.md`：结构地图五件合并为一行 `logs/`（内列五件各自一句话职责，
  内容从旧行搬，`reader.py` 公开函数清单补 `downgrade_heartbeat`）；
  「日志三源格式与文件名前缀见 `log_reader.py` 头注」改指 `logs/reader.py`。

## 测试结果

- `uv run ruff format src/ tests/` 后 `uv run ruff check src/ tests/` 均干净。
- 全量 `uv run pytest tests/ -v`：全部通过（详见交付报告数字）。
- 验收 grep：全仓 `grep -rn "gui\.log_" src/ tests/ --include="*.py"`
  （排除 `logs/` 新路径与 `__pycache__`）零残留；`grep -rn "_downgrade_heartbeat" src/ tests/`
  零残留。
- `git log --follow` 确认 git mv 保历史。

## 遗留问题或下一步计划

- 无功能遗留。历史设计文档（`docs/design/08-gui.md` 文件树等）仍用旧文件名，
  属归档/设计文档不在本票白名单，如需同步另开票。
