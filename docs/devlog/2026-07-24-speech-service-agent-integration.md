# 开发日志

## 2026-07-24

### 语音服务可被 Agent 感知、控制并自动重连

**背景**：此前 PC 语音服务 (`embodied-agent speech pc`) 是外部独立进程：`serve` 启动时只连一次、GUI 预检不检查语音、用户需手动启停、且 `.env` / `.env.example` 并存造成混淆。

**改动内容**：

1. **配置清理**
   - 删除根目录 `.env.example`，只保留根 `.env`（PC 端）和 `deploy/linux/bridge_dist/.env`（EAI_BOX 桥接端）。
   - 更新 `docs/启动指南.md`、`deploy/linux/README.md`，说明两种 `.env` 的分工。

2. **`SpeechClient` 自动重连** (`src/embodied_agent/speech/client.py`)
   - 新增 `_reconnect_loop()`：断线后指数退避（1s → 2s → 4s → ...，上限 10s）无限重试。
   - `connect()` 无论首次是否成功都会启动后台重连任务；语音服务保持可选，连不上不影响文字指令。
   - `speak()` / `speak_file()` / `cancel_speak()` 捕获 `httpx.ConnectError`，防止语音离线时拖垮 Agent。
   - 新增 `on_connection_change(callback)` 连接状态回调。

3. **本地语音服务生命周期管理** (`src/embodied_agent/gui/speech_service.py`)
   - 新增 `LocalSpeechServiceManager`：检查端口、调用 `uv run embodied-agent speech pc`、轮询 `/health` 最多 30s、提供 `start / stop / status`。
   - 只管理 GUI 启动的进程，但外部启动的服务也能被 `status()` 探测到。

4. **预检加入语音** (`src/embodied_agent/gui/server.py`)
   - `_run_precheck()` 新增"语音"项，检查 `speech_url/health` 与 `speech.is_connected`。
   - 失败时显示具体 `msg`。

5. **REST 路由** (`src/embodied_agent/gui/routes.py`)
   - `GET /api/speech/status`
   - `POST /api/speech/start`
   - `POST /api/speech/stop`

6. **前端语音服务面板**
   - 新增 `SpeechServicePanel.vue`：展示服务地址、状态、启动/停止/刷新按钮。
   - `api.js` 新增对应接口；`HomeView.vue` 引入面板；`zh.json` / `en.json` 新增文案。
   - `PrecheckPanel.vue` 支持显示每项的 `msg`。

7. **测试**
   - 新增 `tests/test_speech_client.py`：验证重连任务启动、失败重试、断线状态、TTS 离线不崩、ASR 回调分发。
   - 新增 `tests/test_speech_service_manager.py`：验证端口占用、缺少 uv、命令构造、启动失败 stderr 捕获、停止、状态。
   - 修复 `_reconnect_loop()` 中退避等待未捕获 `asyncio.TimeoutError` 的 bug。

**验证结果**：

- `uv run pytest tests/test_speech_client.py tests/test_speech_service_manager.py -v`：13 passed in ~1.4s。
- `uv run ruff check ...`：通过。
- `npm run build`：通过。

**注意**：`serve` 启动时不会自动拉起 `speech pc`，需通过 GUI 手动控制，避免端口/资源冲突。

---
