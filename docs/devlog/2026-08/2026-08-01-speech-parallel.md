# 2026-08-01 任务二复述播报与建图并行（issue #189）

> 对应 GitHub issue #189。
> 诊断定案：#180 问题 A —— `speech/pc_service.py` 的 TTS 端点把 HTTP 响应押到 `playback_done` 回执后才返回，导致 `await ctx.speech.speak(recap)` 本身阻塞，复述 22.6 s 期间机械臂完全空闲。

## 背景与根因

任务书要求任务二在正式抓放前语音复述装配指令。原实现顺序调用：

```python
await ctx.speech.speak(recap)
await ctx.speech.wait_for_tts_done()
```

实测该 `await` 会阻塞约 22.6 s（#180 问题 A），因为 PC 语音服务端 `speech/pc_service.py` 的 `/v1/tts` 端点把 HTTP 响应延迟到收到 `playback_done` 回执才返回，`speak` 方法在服务端真正播完前不会释放。这导致 `CAPTURE_POSITIONS=3` 的 3 点采样建图必须在复述结束后才开始，机械臂空闲。

## 机制变化

### 复述并行化 + 收口（`assembly_task.py`）

- 改为 `recap_task = asyncio.create_task(ctx.speech.speak(recap))`，让 TTS 在后台运行。
- 立即进入 `_initial_mapping(...)`（`CAPTURE_POSITIONS=3` 时），建图与复述重叠执行。
- 进入单步抓放循环前统一收口：

  ```python
  await recap_task
  await ctx.speech.wait_for_tts_done()
  ctx.check_cancel()
  ```

- 收口保证 `request_id` 单槽不变量（`speech/client.py`）：在 `recap_task` 完成前不得发起下一次 `speak`，否则新的 `request_id` 会覆盖 `_tts_request_id`，导致 `tts.finished` 按 id 精确匹配错位。`_speak_and_wait` 失败路径与结尾 `task_done.wav` 均在收口之后触发，天然满足不变量。

### 停止路径打断在途播报（`orchestrator.py`）

- `_handle_stop_locked` 在 `_cancel_current_task()` 之后、`robot.reset()` 与 `stopped.wav` 之前新增 `await self.ctx.speech.cancel_speak()`。
- 使用 `SpeechClient.cancel_speak()`（已有方法，非新造），避免任务取消后复述仍在后台播放，与 `stopped.wav` 叠播。

## 测试变化

- 新增 `tests/agent/test_speech_parallel.py`：
  1. 并行时序：建图期间 `recap_task` 仍在运行，收口后结束。
  2. `CAPTURE_POSITIONS=1` 时无建图，`create_task` 后立即收口，行为与顺序版等价。
  3. 停止路径：调用停止后 `cancel_speak` 被触发。
- `tests/agent/test_agent_flow.py` 的 `MockSpeech` 补 `cancel_speak` 方法，保持协议一致。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/agent/tasks/assembly_task.py` | 复述改为 `create_task` 后台并行；建图后、循环前收口 |
| `src/embodied_agent/agent/orchestrator.py` | `_handle_stop_locked` 停止路径增加 `await self.ctx.speech.cancel_speak()` |
| `tests/agent/test_speech_parallel.py` | 新增 3 个并行/收口/停止路径用例 |
| `tests/agent/test_agent_flow.py` | `MockSpeech` 补 `cancel_speak` |
| `docs/design/07-agent.md` | 任务二代码块同步为并行实现 |
| `docs/design/00-architecture.md` | 任务二流程步骤 4/5 同步 |
| `src/embodied_agent/agent/AGENTS.md` | `assembly_task.py` 简介同步 |
| `docs/devlog/2026-08/2026-08-01-speech-parallel.md` | 本日志 |

## 测试结果

- `tests/agent/` + `tests/replay/` 共 **291 passed**。
- `tests/replay/test_e2e_replay.py` 单独跑：**1 passed in 41.35 s**（真实 LM Studio，`CAPTURE_POSITIONS=3` 全链路回放）。
- `ruff check` / `ruff format` 通过。

## 取舍与遗留

- **handle_reset 未加 `cancel_speak`**：本票按 issue 范围只做停止路径。reset 先取消任务再播报“已复位”，理论上可能与在途复述短暂叠播，记为遗留观察项。
- **`CAPTURE_POSITIONS=1`**：无建图可并行，行为与顺序版基本等价（`create_task` 后立即收口），收口保证不变量。
- **赛制合规**：任务书要求“边播报边动”，当前实现让复述与 3 点采样建图并行，是否满足现场执裁口径，待赛场确认。
