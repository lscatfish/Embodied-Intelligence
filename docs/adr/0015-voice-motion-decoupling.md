# ADR 0015：播报与运动解耦——Announcer 播报唯一入口

- **状态**：已接受（2026-08-12，grill-with-docs 会话用户逐项拍板）
- **关联**：Issue #340（实施票）、#343（母票/跟踪票）；ADR 0008、#189、#341/#342

任务书任务二.3 要求"语音复述指令内容，启动装配"，未要求一次性播完、也未要求播完才启动装配。现状（#189）把整段复述放到 `asyncio.create_task` 后台，与 3 点建图并行，并在进入单步循环前 `await recap_task + wait_for_tts_done` 收口，以保证 `SpeechClient` 的 `request_id` 单槽不变量。但 #341/#342 把建图缩减为"目标区主观察位一帧建档"后，建图耗时从约 80 s 降到约 1 s，复述收口从"几乎免费"变成关键路径；长复述仍在循环前阻塞，首步运动无法提前开始。本 ADR 把播报与运动彻底解耦，并把单槽不变量从"调用方纪律"收敛为模块机制。

## 决策

1. **播报唯一入口 `Announcer`（`src/embodied_agent/speech/announcer.py`）**。Agent 层所有业务播报经 `ctx.announcer` 发出，不再直接调用 `ctx.speech.speak` / `speak_file`。`Announcer` 内部维护 `asyncio.Queue` + 惰性创建的消费协程，逐条 `speak` / `speak_file` 并 `wait_for_tts_done`，FIFO 串行、零重叠、零重复。`SpeechClient` 的 `request_id` 单槽不变量由此变为模块内部机制，业务侧不可能再撞车。

2. **`announce(text)` / `announce_file(wav)` 入队即返（fire-and-forget）**。调用方不等待播报完成即可继续运动，播报与运动真正并行。`announce_and_wait(text)` / `announce_file_and_wait(wav_path)` 是 `announce` + `wait_idle` 的组合，供必须收口的场景（任务一识别结果、任务卡拍照失败、复位/异常提示、停止提示）使用；`wait_idle()` 仍保留给测试断言等场景。

3. **拆碎即复述，退役长复述收口**。任务二不再生成整段长复述并在循环前 `wait_for_tts_done`。改为：
   - AI 解析成功后立即 `announce` 总起句：`"识别完成，我将执行以下装配指令，共 N 步。"`（与建图并行，agent/recap 日志动作保留）；
   - `_execute_one` 步首 `announce` 分句：`"第{seq}步，把{X}方块放到{Y}托盘上。"`（每步恰好一次，触发点唯一）；
   - 重拍、双帧复核、反应式视觉搜索等内部机制不触发播报；
   - 6 条分句与任务卡指令逐字对应，合计覆盖任务书"复述指令内容"要求。

4. **失败播报 fire-and-forget**。6 条失败句（托盘占用 / 方块缺失 / 托盘识别失败 / 板位姿跟随中止 / 放置异常 / 板对齐失败）均通过 `_announce` 辅助方法入队即返，运动不等播报；Announcer FIFO 保证它们先于下一步预告句播完，不串台不盖播。

5. **打断语义 = 清队列 + 掐在途**。`Announcer.cancel()` 丢弃全部未播条目，并调用底层 `cancel_speak()` 停止在途播报；之后可立即 `announce` 新条目。为处理"`speak` 的 HTTP 在 `cancel` 途中才落到服务端"的竞态，`Announcer` 维护 `_epoch` 代际计数：`cancel()` 代际加一，worker 出队后记录当前代际，若 `speak` 返回后发现代际已变，说明首次 `cancel_speak` 未掐到本条在途播报，随即补发第二次 `cancel_speak`，保证"在途必断"。编排器停止路径用 `ctx.announcer.cancel()` 替代 `ctx.speech.cancel_speak()`，避免任务取消后队列残留继续发声、与 `stopped.wav` 叠播。

6. **组合根生命周期**。`cli.py` 组合根创建 `Announcer(speech_client)` 并注入 `AgentContext`；`_close_runtime` 先 `announcer.close()` 再断语音连接，`close()` 取消消费协程并丢弃未播条目。

7. **单条失败不卡队列**。消费协程捕获单条播报异常并记日志，继续处理下一条，不中断队列。

## 后果

- `AgentContext` 新增 `announcer: AnnouncerProtocol` 字段；`speech` 仅保留输入侧（唤醒 / ASR 回调、连接管理）。
- `src/embodied_agent/agent/protocols.py` 新增 `AnnouncerProtocol`。
- 任务一、任务二、`orchestrator` 的全部业务播报迁移到 `Announcer`；`_build_recap_text` 删除。
- `gui/task_image_presentation.py` 的 recap 活动解析兼容总起句：优先用正则 `共\s*(\d+)\s*步` 取总步数，旧"第 N 步取最大"回落保留。
- 测试：`tests/speech/test_announcer.py` 覆盖 FIFO 串行、`cancel` 清队列 + 掐在途、离线不阻塞、单条失败不卡队列、`wait_idle` 五性质；`tests/agent/test_speech_parallel.py` 重写，验证 #189 的"进循环前收口"不变量被 #340 正式反转；流程/回放测试断言"总起句一句 + 分句每步一次按任务序"。
- 任务书合规：6 句分句与任务卡指令逐字对应，总起句 + 分句合计满足"语音复述指令内容，启动装配"，未要求一次性播完。
