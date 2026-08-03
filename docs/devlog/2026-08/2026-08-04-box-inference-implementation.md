# 2026-08-04 盒子端推理实现（issue #231）

## 本次会话

按 spec issue #231 / 设计共识 `docs/design/box-inference-plan.md` 分阶段实现盒子端推理
（语音推理位置双模式：PC 端推理 / 盒子端推理），每阶段独立提交。

## 修改文件

- `deploy/linux/speech_dist/`（新增）：盒子端推理自包含部署包（pc_service 本地音频化、playback、
  log_push、engines 铺平拷贝、setup.sh、.env、systemd 单元、README）。
- `deploy/linux/remote_deploy.py`：`--package bridge|speech` + `--force-models`（模型 sha256 增量同步）。
- `src/embodied_agent/gui/ops/model_sync.py`（新增）：模型 manifest（SHA-256）增量同步。
- `src/embodied_agent/gui/ops/speech_box_deploy.py`（新增）：SpeechBoxDeployer（代码+模型+setup+systemd+健康验证）。
- `src/embodied_agent/gui/ops/speech_box_env.py`（新增）：speech_dist/.env 读写。
- `src/embodied_agent/config.py`：新增 `speech_inference_location` / `speech_box_ip`。
- `src/embodied_agent/gui/api/speech.py`：`/speech/inference-location` GET/POST + 盒子模式 status。
- `src/embodied_agent/gui/api/eai.py`：部署目标 `package`（bridge/speech）+ `/eai_box/speech_env`。
- `src/embodied_agent/gui/frontend/`：SpeechServicePanel 推理位置选择器、EaiBoxPanel 部署目标/强制重传、
  api.js、locales zh/en。
- 测试：`tests/speech/test_box_speech_pipeline.py`、`tests/speech/test_box_log_push.py`、
  `tests/gui/test_speech_box_deploy.py`、`tests/gui/test_inference_location.py`。
- 文档：根 `AGENTS.md`、`speech/AGENTS.md`、`deploy/linux/README.md`、`gui/AGENTS.md`。

## 功能点

- 盒子端推理包：唤醒/VAD/ASR/TTS 全在盒子 CPU 运行，本地音频采集/播放，对外接口与 PC 端一致（8765）；
  日志 WS 推 PC 8081（source=speech，队列+独立 sender 不阻塞）。
- 部署：GUI 与 CLI 双入口；模型 manifest 增量传输（首次 ~1GB，之后跳过未变化）；systemd `eai-speech.service`。
- 切换：前端"推理位置"选择器；切盒子前先验 /health；本地语音服务自动跟随起停；SpeechClient 热更新；
  主服务启动不自动拉起语音（现状保持）。

## 测试结果

- 新增 22 个测试全过（盒子管线 3、日志推送 2、部署 ops 7、推理位置 API 10）。
- 相关既有测试（gui routes/speech_env/service_status、speech client/service manager）66+61 全过。
- 前端 `npm run build` 通过（113 modules）。
- ruff 检查通过。

## 遗留问题 / 下一步

- 真机（盒子）实测：CPU 解码延迟、aplay 播放、日志回传；识别延迟以现场实测为准，ASR 不降级。
- 前端 i18n 英文文案复核；部署进度前端展示已具备（steps），未做单独进度条。
- 开新 PR 并链接取代 PR #166；合入后关闭 #166。
