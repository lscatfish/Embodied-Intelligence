# issue #237：修复盒端固定语音播报路径

## 修改文件

- `src/embodied_agent/speech/config.py`
- `src/embodied_agent/speech/pc_service.py`
- `deploy/linux/speech_dist/config.py`
- `deploy/linux/speech_dist/pc_service.py`
- `src/embodied_agent/speech/AGENTS.md`
- `deploy/linux/speech_dist/README.md`
- `tests/speech/test_box_speech_pipeline.py`

## 新增/变更的功能点

- 现场日志中盒端收到 `__file__:assets\\speech\\not_clear.wav` 后立即 `TTS failed`；`start_task1.wav` 等固定播报同样失败，而 Piper 动态文本能正常播放。
- 盒子只读检查确认 `~/MyProj/speech_models/speech/not_clear.wav` 等 8 个素材均已由既有 manifest 同步，失败原因不是素材缺失，而是 Linux 服务把 PC 的 Windows 相对路径直接当成本机路径。
- `SpeechConfig.assets_dir` 新增服务端固定素材目录（环境变量 `AUBO_SPEECH_ASSETS_DIR`）：PC 默认仓库 `assets/speech/`，盒端默认 `~/MyProj/speech_models/speech/`。
- 固定 WAV 加载保留服务端原路径可用的兼容语义；原路径不存在时统一处理 Windows/Unix 分隔符，按文件名映射到当前服务自己的素材目录。
- 未复制第二份音频、未修改 TTS 协议、未修改盒子 decoder 或其他模型文件。

## 测试结果

- 修复前最小回归：`uv run pytest tests/speech/test_box_speech_pipeline.py::TestLocalTts::test_prebuilt_asset_resolves_pc_windows_path_in_box_assets -q`，`1 failed`，错误与现场一致。
- 修复后同一回归：`1 passed`。
- `uv run pytest tests/speech tests/deploy tests/gui/test_speech_box_deploy.py -q`：`124 passed, 2 skipped, 8 warnings`。
- `uv run ruff check src/ tests/`：通过。
- 真实盒子 `192.168.0.197`：健康检查全部通过；重放 `__file__:assets\\speech\\not_clear.wav` 返回 HTTP 200、`ok=true`、`played=true`，实际音频时长约 2.66 秒。
- 真实验证只更新 `speech_dist/config.py` 与 `speech_dist/pc_service.py`，更新前保留时间戳备份；验证后服务恢复 inactive/disabled。decoder 验证前后 `stat` 完全一致，未修改模型文件。

## 遗留问题或下一步计划

- 无。
