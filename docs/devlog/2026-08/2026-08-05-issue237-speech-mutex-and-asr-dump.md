# 2026-08-05 issue #237 语音服务互斥 + ASR 调试转储 + 前端选项卡回退修复

## 本次修改了哪些文件

- `src/embodied_agent/gui/ops/eai_deploy.py`：新增 `PEER_SERVICE_NAME = "eai-speech.service"`；`UNIT_TEMPLATE` 的 `[Unit]` 段新增 `Conflicts=eai-speech.service`；`_install_service` 在 daemon-reload 后新增「停用对端语音服务(互斥)」步骤。
- `src/embodied_agent/gui/ops/speech_box_deploy.py`：镜像改动（`PEER_SERVICE_NAME = "eai-bridge.service"`，`Conflicts=eai-bridge.service`，部署时停用对端）。
- `src/embodied_agent/gui/api/eai.py`：新增 `_peer_service_name(package)`；`POST /api/eai_box/start` 改为先 `systemctl --user stop <对端服务>` 再 start 目标服务（对端未安装/未运行不阻塞）。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue`：`target` 不再写死 `'bridge'`，`mounted` 时先调用 `api.getInferenceLocation()` 初始化为 `'speech'`（`location=box`）或 `'bridge'`。
- `src/embodied_agent/speech/config.py` + `src/embodied_agent/speech/pc_service.py`：`SpeechConfig` 新增 `debug_dump_dir`（环境变量 `AUBO_SPEECH_DEBUG_DUMP_DIR`）；`pc_service.py` 新增 `dump_asr_debug_wav()`，VAD `speech_end` 解码前把喂给 ASR 的音频段写成 16bit 单声道 wav。
- `deploy/linux/speech_dist/config.py` + `deploy/linux/speech_dist/pc_service.py`：与 src 同步（铺平拷贝纪律）。
- 测试：
  - `tests/deploy/test_eai_deploy.py`：+2（unit Conflicts、安装停用对端）。
  - 新建 `tests/deploy/test_speech_box_deploy.py`：2 个（unit Conflicts、安装停用对端）。
  - `tests/gui/test_inference_location.py`：新增 `TestEaiBoxStartMutex` +2（start 先停对端）。
  - 新建 `tests/speech/test_asr_debug_dump.py`：3 个（默认关闭、roundtrip、超界截断）。
- 文档：
  - 新建 `docs/devlog/2026-08/2026-08-05-issue237-speech-mutex-and-asr-dump.md`（本文件）。
  - 更新 `deploy/linux/speech_dist/README.md`：环境变量表追加 `AUBO_SPEECH_DEBUG_DUMP_DIR`，注意事项新增互斥说明。
  - 更新 `deploy/linux/bridge_dist/README.md`：注意事项新增互斥说明。
  - 更新 `src/embodied_agent/gui/AGENTS.md`：`POST /api/eai_box/start|stop|status` 条目补充 start 会先停对端语音服务。

## 新增/变更的功能点

### 1. 两语音服务互斥（issue #237）

`eai-bridge.service`（PC 端推理音频桥）与 `eai-speech.service`（盒子端推理语音服务）同时运行会抢同一麦克风/喇叭。修复：

- systemd unit 模板互斥声明：
  - bridge：`Conflicts=eai-speech.service`
  - speech：`Conflicts=eai-bridge.service`
- 部署任意一方时，在 `daemon-reload` 后自动 `systemctl --user disable --now <对端服务> 2>&1 || true`，对端未安装不阻塞部署。
- `POST /api/eai_box/start` 启动目标服务前，先 `systemctl --user stop <对端服务> 2>/dev/null`；stop/status 端点行为不变。

### 2. 前端环境配置面板选项卡回退修复（issue #237）

`EaiBoxEnvPanel` 原把 `target` 写死为 `'bridge'`，切到盒子端推理后回到首页会跳回 bridge 配置。修复：

- `mounted` 时调用 `api.getInferenceLocation()`，按 `location === 'box' ? 'speech' : 'bridge'` 初始化 `target`。
- 与 `EaiBoxPanel` 的部署目标口径一致。

### 3. ASR 调试音频转储开关（issue #237 取证）

- `SpeechConfig` 新增 `debug_dump_dir: Path | None = None`，对应环境变量 `AUBO_SPEECH_DEBUG_DUMP_DIR`；默认空/未设置即关闭。
- `pc_service.py` 新增 `dump_asr_debug_wav(dump_dir, audio, sample_rate)`：
  - 在 VAD `speech_end`、ASR 解码前调用。
  - 输出 16bit 单声道 wav，文件名 `asr_dump_<YYYYMMDD_HHMMSS_μs>.wav`。
  - 超界样本截断到 `[-1, 1]`，避免环绕失真。
  - 写完后记 `info` 日志 `ASR debug wav dumped: <path>`。
- `src/embodied_agent/speech/` 与 `deploy/linux/speech_dist/` 两份实现同步。

## 测试结果

- `uv run pytest tests/speech/ tests/deploy/ tests/gui/`：**274 passed, 2 skipped**
- `uv run ruff check src/ tests/`：通过
- 改动文件 `ruff format --check`：通过

## 遗留问题或下一步计划

- issue #237 的 ASR 乱码根因待盒子上线后定论：PC 侧同模型同代码解码正常（`start_task1.wav` → `开始执行场景识别任务。`），噪声/静音/残片/丢块 30% 的对照实验均不产生乱码，盒上模型经 SHA-256 manifest 与 PC 一致；嫌疑指向 aarch64 上 int8 推理运行时或实时采集链路。上线后两步验证：
  1. 盒子上直接用 venv 跑 `engines/qwen3_asr.Qwen3ASR.recognize` 解码已知 wav（绕开采集链路）。
  2. `.env` 设 `AUBO_SPEECH_DEBUG_DUMP_DIR` 复现后取转储 wav 回 PC 对比解码。
- 互斥修复需重新部署对应包（部署会写新 unit 并停用对端）或在部署面板手动停止对端后才完全生效；旧 unit 未重新部署前不会自动获得 `Conflicts`。
