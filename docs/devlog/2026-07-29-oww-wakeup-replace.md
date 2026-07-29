# 2026-07-29 openWakeWord 唤醒引擎替换 Azure

> 本分支解决 GitHub issue #22（openWakeWord 替换 Azure 的选型登记单）。

## 修改文件

- `src/embodied_agent/speech/engines/oww_wakeup.py` — 新增 OwwWakeWord 引擎
- `src/embodied_agent/speech/engines/base.py` — 工厂函数添加 "oww" 分支
- `src/embodied_agent/speech/config.py` — SpeechConfig 添加 oww 配置字段
- `src/embodied_agent/speech/pc_service.py` — 传递 oww 参数、health check 适配、wakeup_source 动态化
- `pyproject.toml` — speech/speech-pc extra 补 scikit-learn、scipy
- `tests/speech/test_oww_wakeup.py` — 9 个单元测试

### 本次删除 porcupine 引擎

- `src/embodied_agent/speech/engines/porcupine_wakeup.py` — 删除整个文件
- `src/embodied_agent/speech/engines/base.py` — 工厂函数移除 "porcupine" 分支
- `src/embodied_agent/speech/config.py` — `wakeup_engine` 的 Literal 收窄为 `["azure", "oww"]`
- `pyproject.toml` — 移除 pvporcupine 依赖

## 功能点

- 实现 `OwwWakeWord(WakeWordEngine)`：基于 openWakeWord embedding 模型 + sklearn LogisticRegression
- 接口完全兼容：`process(pcm) -> int`、`reset()`，SpeechPipeline 无需改动
- 配置切换：`.env` 中设置 `AUBO_SPEECH_WAKEUP_ENGINE=oww` 即可启用
- Azure 引擎保留不删除，VAD 保留，均为 CPU 推理
- onnxruntime-gpu 版本未变（>=1.24,<1.25）

## 测试结果

- 9 passed（接口验证、检测逻辑、冷却机制、工厂函数）
- onnxruntime-gpu 版本未受影响

## 使用方式

```bash
# .env 中切换引擎
AUBO_SPEECH_WAKEUP_ENGINE=oww
AUBO_SPEECH_OWW_THRESHOLD=0.6

# 模型文件位置
# openWakeWord/models/melspectrogram.onnx
# openWakeWord/models/embedding_model.onnx
# openWakeWord/output/xiaoju_wakeword.pkl
```

## 遗留 / 下一步

- [ ] 上机联调验证误唤醒率
- [ ] 考虑将 pkl 替换为 ONNX 格式（消除 pickle 依赖）
- [ ] 更多负样本场景覆盖（日常对话、环境噪声）
