# 2026-07-29 语音唤醒引擎切换下拉框（azure / oww）

## 背景

speech pc 管线已支持 openWakeWord（oww）后端，但根 `.env` 缺少 `AUBO_SPEECH_WAKEUP_ENGINE`
配置项，Web 前端「PC 语音服务」面板也没有切换入口。本次补齐前后端：下拉框选择引擎 →
写入 `.env` → 若服务运行中弹确认框重启生效。

## 修改文件

### 新增

- `src/embodied_agent/gui/ops/speech_env.py`
  根 `.env` 中 `AUBO_SPEECH_WAKEUP_ENGINE` 的白名单读写模块（模式对齐 `env_file.py`）：
  - `read_wakeup_engine()`：文件/键缺失或值非法时回落默认 `azure`
  - `engine_readiness()`：检查两引擎模型文件是否就绪（azure 查 keyword_model_path；
    oww 查 melspectrogram.onnx + embedding_model.onnx + 分类器 pkl）
  - `update_wakeup_engine(engine)`：非法值抛 ValueError；保留其余行，键不存在则追加
- `tests/gui/test_speech_env.py`
  11 个测试：读/写单元测试 + `GET/POST /api/speech/env` 路由集成测试（含 400 校验），
  autouse fixture monkeypatch ENV_PATH 到 tmp_path，不碰真实 `.env`。

### 修改

- `src/embodied_agent/gui/routes.py`
  新增 `SpeechEnvUpdateRequest` 模型与两条路由：
  - `GET /api/speech/env`：返回当前引擎 + 两引擎模型就绪状态
  - `POST /api/speech/env`：白名单校验后写 `.env`，非法值 400
- `src/embodied_agent/gui/frontend/src/api.js`
  新增 `getSpeechEnv` / `updateSpeechEnv`。
- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue`
  新增唤醒引擎下拉框（模型缺失的选项带「模型缺失」标注）+ 保存按钮
  （值未变时禁用）。保存时若服务运行中，弹 confirm 询问是否立即重启
  （模型缺失时确认文案前置警告，不阻断保存），确认后走既有 stop + start。
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json`
  新增 speechServicePanel 下 wakeupEngine / engineAzure / engineOww / modelMissing /
  save / saved / saveFailed / restartConfirm / restartWarnMissing / restarted 文案。
- `src/embodied_agent/gui/ops/speech_service.py`
  **bug 修复**：`stop()` 中 `taskkill` 返回后端口可能尚未释放，紧接的 `start()`
  会与残留端口竞争导致重启失败。修复为 kill 成功后轮询等待端口真正释放
  （最多 5s）再返回。

## 功能点

1. Web「PC 语音服务」面板可切换唤醒引擎（azure / oww），写入根 `.env`。
2. GET 接口附带两引擎模型就绪状态，前端在下拉选项上标注「模型缺失」，
   保存时仅警告不阻断。
3. 服务运行中保存 → confirm 弹窗 → 确认后自动 stop + start，新引擎即时生效。
4. 修复 stop→start 连续调用的端口释放竞态。

## 测试结果

- `uv run pytest tests/gui/test_speech_env.py -v`：11 passed
- 回归：`uv run pytest tests/gui/ tests/speech/ -q`：**158 passed, 2 skipped**
- `uv run ruff check src/embodied_agent/gui/ tests/gui/`：All checks passed!
- 浏览器手动验证（Playwright）：
  - 下拉框正确回显 `.env` 当前值，两引擎均就绪时无缺失标注
  - 保存写入 `.env` 已核实（grep 确认）
  - 服务运行中保存 → confirm → 重启成功，`/api/speech/status` 回到 `ready:true`，
    speech_console 日志确认新进程加载了切换后的引擎
    （oww：`OwwWakeWord 初始化完成`；azure：`Azure keyword recognition cycle armed`）

## 遗留问题 / 下一步

- 无阻塞项。oww 引擎真机唤醒效果待现场验证（属既有待办「小具同学正式唤醒词模型」范畴）。
