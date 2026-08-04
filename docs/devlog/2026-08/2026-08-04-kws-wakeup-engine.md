# 2026-08-04 KWS 唤醒引擎：sherpa-onnx 替代 openWakeWord（issue #234）

## 本次修改

- 新增 `src/embodied_agent/speech/engines/kws_wakeup.py`：sherpa-onnx KeywordSpotter 中文唤醒引擎
  （WenetSpeech zipformer 拼音建模，关键词"小具同学"；Windows 下预加载 venv onnxruntime DLL，
  规避 System32 旧版 1.17 DLL 的 API 版本协商失败）
- `speech/config.py`：唤醒引擎枚举收窄为 azure/kws；新增 `kws_model_dir / kws_keywords_file /
  kws_threshold / kws_num_threads`，删除 `oww_*` 字段
- `speech/engines/base.py` 工厂、`speech/pc_service.py` 参数透传与 `/health` 就绪检查同步
- 删除 `engines/oww_wakeup.py`、`tests/speech/test_oww_wakeup.py`（openWakeWord 工作区保留、标注废弃）
- GUI：`speech_env.py` 白名单与就绪检查、`speech_box_env.py` 盒子白名单键、
  `SpeechServicePanel.vue` 下拉 azure/kws、中英文 locales
- 部署：`deploy/linux/speech_dist/` 同步（config/pc_service/engines + 删除 oww 引擎），
  `remote_deploy.py` 与 `speech_box_deploy.py` 模型清单 OWW→KWS，部署 README 同步
- 新增 `tests/speech/test_kws_wakeup.py`；`kws/` 目录落库评估脚本（模型文件 gitignore）
- 文档：`speech/AGENTS.md`、根 `AGENTS.md`（kws 目录 + openWakeWord 废弃）、`gui/AGENTS.md`、
  `openWakeWord/AGENTS.md`、`openWakeWord/README.md` 废弃标注

## 新增/变更功能点

- 唤醒引擎 kws：完全离线、中文原生（拼音建模）、流式、CPU 毫秒级推理（约 50 倍实时）
- 默认引擎保持 azure，GUI 可手动切 kws；真麦验收达标后再切 kws 为默认（不做自动故障转移）
- spike 实测：正样本 11/11 命中；普通话真实对话 218 分钟 + 静音底噪 0 误触发；
  两个"误报"样本经确认含唤醒词/同音词（负样本标注错误）

## 测试结果

- `tests/speech/test_kws_wakeup.py`：10 passed（真实模型样本回归，阈值/冷却/reset/工厂）
- 语音全量：74 passed, 2 skipped
- 全量套件：964 passed, 8 skipped（曾出现 1 例 ai 重试用例套件级偶发，单独/目录级复跑均通过）
- `ruff check src/ tests/ deploy/linux/remote_deploy.py deploy/linux/speech_dist/`：通过
- 前端 `npm run build`：通过（113 modules）

## 补充：实时录音测试脚本

- 新增 `kws/demo_realtime.py`：对应 `openWakeWord/demo_realtime.py` 的实时录音测试；
  复用产品引擎 `KwsWakeWord` 与 `SpeechConfig` 默认配置（阈值 0.4、模型/关键词路径），
  麦克风 16k 单声道采集、100ms 分片喂引擎，检测到"小具同学"打印提示，引擎内置 2 秒冷却。
- 验证：`ruff check` 通过；脚本启动 sanity 通过（引擎加载、横幅打印）。

## 遗留问题/下一步

- 真麦现场验收：连喊 10 次命中 ≥9、现场噪声/对话 1 小时误触发 ≤1、唤醒到应答 ≤1.5s；
  达标后把 `AUBO_SPEECH_WAKEUP_ENGINE` 默认切换为 kws
- 盒子端推理需在真机验证 KWS 模型 aarch64 CPU 性能（模型已入部署清单）
- 前端 `dist/` 为构建产物不入库，现场需重新 `npm run build` 后生效
