# speech_assets

批量生成预合成 TTS 语音文件，避免实时合成延迟。

## 基本信息

- 创建时间：2026-07-23
- 创建人：lscatfish（feat: 生成 8 个预合成语音文件 + 合成脚本）
- 维护人：lscatfish（2026-07-24 更新模型路径至 speech_models/）

## 功能

- 使用 Piper TTS 中文模型（zh_CN-huayan-medium.onnx）合成固定语句
- 生成 8 个 WAV 文件到 `assets/speech/`：
  - `wakeup_reply.wav`：我已就绪，请下达指令
  - `not_clear.wav`：小具没有听清楚，请再讲一遍
  - `start_task1.wav`：开始执行场景识别任务
  - `start_task2.wav`：开始执行智能装配任务
  - `task_done.wav`：任务已完成
  - `all_done.wav`：两个任务均已完成
  - `stopped.wav`：已停止，机器人已复位
  - `card_failed.wav`：任务卡识别失败，请确认任务卡位置
- 输出单声道 16bit WAV

## 用法

```bash
uv run python tools/speech_assets/main.py
```

## 依赖

需要模型文件 `speech_models/tts/zh/zh_CN-huayan-medium.onnx`。
