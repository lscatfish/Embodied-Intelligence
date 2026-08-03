# 2026-08-01 EAI_BOX 桥接依赖提示 + 语音 console 日志隔离（issue #122 / #124）

分支：`fix/122-124-eai-box-ux-logs`

## 背景

- **issue #122**：EAI_BOX bridge 是 PC 语音服务的硬外设，PC 语音服务未启动时桥接会崩溃循环，`systemctl is-active` 永远拿不到 active。前端用户点击「启动桥接」后若 PC 语音服务没开，状态条直接显示「未连接」，误以为是桥接/盒子故障。
- **issue #124**：GUI 启动本地语音服务时把子进程 `stdout/stderr` 重定向到 `speech_console_*.log`，该前缀撞上 `FileLogTail` / `log_reader` 的 `speech_*` glob，原始 console 文本被当作结构化 JSONL 日志源，污染 Web 日志查看器；同时 `pc_service.py` 默认 DEBUG 级 stderr sink 把看门狗每 5s 的 `pc hb alive` 心跳也灌进同一 console 文件，进一步加剧刷屏。

## 修改点

### issue #124：console 日志与 JSONL 数据源隔离

#### A. 重命名 GUI 启动语音服务的 console 捕获文件
`src/embodied_agent/gui/ops/speech_service.py`：
`LocalSpeechServiceManager.start()` 生成的子进程 `stdout/stderr` 日志文件从 `data/logs/speech_console_YYYYmmdd_HHMMSS.log` 改名为 `data/logs/console_speech_YYYYmmdd_HHMMSS.log`。
原因：`speech_console_*` 前缀落入 `speech_*` glob，原始 console 文本会遮蔽/混入 JSONL 语音日志源。

#### B. PC 语音服务内部日志 sink 重新分级
`src/embodied_agent/speech/pc_service.py`：
- 新增 `_configure_logging(log_dir)`，`run_pc_service()` 在启动 uvicorn 前调用它。
- `logger.remove()` 移除 loguru 默认 DEBUG 级 stderr sink，改挂 `sys.stderr` WARNING 级 sink。
- INFO+ 仍写 `data/logs/speech_{ts}.log` JSONL（由 `_JsonFileSink` 写入），供 Web 日志查看器作为 speech 源消费。
- 效果：看门狗每 5s 的 DEBUG 心跳 `pc hb alive` 不再进入 console 捕获文件，console 文件回归崩溃/告警取证本位；文件 sink 启动失败仅 warning，不阻塞服务启动。

#### C. 日志读取器排除 `console_*` 文件
`src/embodied_agent/gui/log_reader.py`：
- `_source_files` 的 agent 分支排除列表增加 `console_` 前缀。
- 文件头注更新：明确 `console_*`（如 `console_speech_{ts}.log`）是 GUI 拉起子进程时的 stdout/stderr 崩溃取证文件，内容未经归一化，不属于任何日志源，tail 与历史读取一律排除。

### issue #122：桥接启动时明确提示缺少 PC 语音服务

#### D. `/api/eai_box/status` 区分「等待 PC 语音服务」与真异常
`src/embodied_agent/gui/routes.py` `POST /api/eai_box/status`：
- `systemctl --user is-active` 返回非 active 时，额外经 `asyncio.to_thread(gui.speech_service.is_running)` 探测 PC 语音服务状态。
- 若 PC 语音服务未运行，返回：
  ```json
  {"ok": false, "waiting_pc_speech": true,
   "msg": "桥接等待 PC 语音服务（未启动），systemd: <原状态>"}
  ```
- 若 PC 语音服务在跑，维持原行为返回 `未运行(<状态>)`。

#### E. 前端启动桥接后给出黄色提示条与连带启动入口
`src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue`：
- 启动桥接后检查 `api.speechStatus()`；若未运行或后端返回 `waiting_pc_speech`，显示黄色提示条。
- 提示条文案为 `eaiBoxPanel.pcSpeechMissing`，并提供「一并启动 PC 语音服务」按钮（调 `api.speechStart`），手动连带、不静默自动启动。
- 按钮状态文案用 `startPcSpeech` / `startingPcSpeech`。

`src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json`：
新增 `eaiBoxPanel.pcSpeechMissing`、`eaiBoxPanel.startPcSpeech`、`eaiBoxPanel.startingPcSpeech` 三条文案。

## 测试结果

- 新增 `tests/speech/test_pc_service_logging.py`（2 条：sink 级别配置、文件 sink 失败不阻塞）
- 新增 `tests/gui/test_routes.py` `TestEaiBoxStatusRoute`（3 条：等待 PC 语音服务 / 真异常 / 运行中）
- 新增 `tests/gui/test_log_viewer.py` 2 条（console 文件不进任何日志源、tail 不选 console 文件）
- 更新 `tests/speech/test_speech_service_manager.py`：断言 console 文件名为 `console_speech_` 前缀且不以 `speech_` 开头；`test_manager_uses_repo_root_as_cwd` 改为断言 `pyproject.toml` 存在，兼容 worktree
- 全量 `uv run pytest tests/ -q` -> **774 passed, 8 skipped**
- `uv run ruff check src/ tests/` -> All checks passed
- 前端 `npm run build` 通过

## 遗留 / 明确不做

- **bridge 重连循环**：属 issue #100 范畴，本次未做。
- **头部状态条第三态**：徽标仍维持既有二态，未新增「等待依赖」态。
- **静默自动连带启动**：前端仅提供手动按钮，不自动启动 PC 语音服务，避免误操作。
- **历史 `speech_console_*` 旧文件清理**：停止写入后文件 mtime 变旧自然让位，本次不主动清理。
- **`proxy_console_*.log` 仍落入 agent 日志桶**：`gui/eai_deploy.py` 的 PC 代理 console 文件目前仍会被 `log_reader` 读到 agent 源，与本次 `console_speech_*` 的处理尚未拉齐，待后续统一处理。
