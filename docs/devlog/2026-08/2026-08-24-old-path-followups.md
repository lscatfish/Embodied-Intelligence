# 2026-08-24 文档/docstring 旧路径残留收口（#854 / #855）

## 背景

#838 已把 `gui/` 五件日志文件收编进 `gui/logs/`（logger/reader/ingest/tail/visibility，
去前缀）；#839 已把 `ops/` 五件 speech 文件收编进 `gui/ops/speech/`
（service/location/env/box_env/box_deploy，去前缀）。两票 PR（#856/#857）已开未合入
building，本票为文档先行对齐新结构（纯文档/docstring 小改，不跑测试套件）。

## 变更点

### #854：`docs/design/08-gui.md` 旧 `log_*` 路径引用对齐 `gui/logs/`

- `log_reader.py` → `logs/reader.py`（正文「三源聚合」与「心跳降级」两处）
- 文件结构树：`logger.py`/`log_reader.py`/`log_ingest.py`/`log_tail.py` 四条顶层条目
  收编为 `logs/` 子包（logger/reader/ingest/tail/visibility 五件，补上原树缺失的
  visibility.py）

### #855 ST-3：`docs/design/05-speech.md` 旧语音模块名对齐 `gui/ops/speech/`

- `gui/speech_service.py` → `gui/ops/speech/service.py`（概述、GUI 本地语音服务管理、
  事故根因三处）

### #855 ST-1 / ST-2：两处 docstring

- `src/embodied_agent/env_edit.py:4`：`gui/ops 三个模块（env_file / speech_env /
  speech_box_env）` → `（env_file / speech/env / speech/box_env）`（issue 正文写
  `gui/ops/env_edit.py` 系路径笔误，实际文件为共享模块 `src/embodied_agent/env_edit.py`）
- `src/embodied_agent/gui/ops/model_sync.py:6`：`GUI 部署器（speech_box_deploy）` →
  `GUI 部署器（gui/ops/speech/box_deploy.py）`

## 归档口径判断

两份设计文档（08-gui.md / 05-speech.md）文首均无「历史归档」性质声明，属现行设计
文档（08-gui.md 文件结构节已带「现行文件清单以 gui/AGENTS.md 为准」指针），故采用
「正文全量更新」口径而非「文首补一行保守处理」。

## 测试结果

- `uv run ruff check src/embodied_agent/env_edit.py src/embodied_agent/gui/ops/model_sync.py`：
  通过（All checks passed）
- `uv run ruff format --check`：2 files already formatted
- grep 复核：08-gui.md 无旧 `gui/log_` 残留（`logs/` 新路径除外；`log_ingest_port`
  为配置键、`LogIngestServer` 为类名，均非文件路径）；05-speech.md 与两 docstring
  无旧模块名残留
- 纯文档/docstring 改动，未跑测试套件

## 遗留问题

- `docs/design/05-speech.md:330` 事故根因段写 `gui/eai_deploy.py`，实际路径为
  `gui/ops/eai_deploy.py`（缺 `ops/` 段）——非 #839 五件 speech 文件、非本票白名单
  范围，未改动，建议主代理开 issue 或随后续 docs PR 一并修正
