# 2026-09-02 issue #1058：Qwen3-ASR 引擎初始化/解码失败静默吞掉返空串

## 背景与结论

issue #1058 复查结论属实（真问题，含原票三处夸大修正）。核心事实三点成立：

1. `engines/qwen3_asr.py::init_asr_engine` 的 `except Exception:` 分支把初始化失败
   （CUDA OOM/驱动错误/模型缺失等一切异常）静默吞掉返回 `False`，无任何日志——失败原因
   对外不可见（aubo_dev 原版同样静默，移植时原样带来）。
2. `decode()` 在初始化失败时返回 `""`，与「正常识别但无文本」不可区分——流式接口相对
   aubo_dev `recognize()` 的 `[False, "not_initialized"]` 显式失败语义是语义降级。
3. `protocol.py` 事件表定义 `asr.failed`（赛事协议草案第 4/5 节亦明文要求），但全仓
   （src 三副本 + deploy 两副本）零发布方、零消费方——契约存在而实现零落地。

原票三处夸大已核实修正：
- 启动路径并非静默：`SpeechPipeline.__init__` 初始化失败会 `raise RuntimeError`（服务起不来、
  `/health` 的 `checks.pipeline=false` 可见），静默链仅在懒重建/卸载后重新初始化失败路径上；
- 静默链默认不可达：`asr_idle_unload_s` 默认 `0.0`（显存常驻），仅当显式启用卸载保险后
  懒重建失败路径才可达（这正是 05-speech.md 定案保留的保险模式）；
- 量级：~4s 是成功加载的代价，失败代价毫秒~秒级不等，非原票所述。

## 变更

- `engines/qwen3_asr.py`（src + `deploy/linux/speech_dist/engines/qwen3_asr.py` 同步）：
  - `init_asr_engine` 失败分支补 `logger.warning(f"Qwen3ASR init failed: {exc}")`（不改
    bool 返回契约，aubo_dev 兼容接口保持）；
  - 新增只读快照 `is_loaded`（先例：`AzureKeywordWakeWord.queue_size`），供服务层区分
    「引擎失败」与「正常空识别」。
- `pc/pc_service.py`（src + `deploy/linux/speech_dist/pc_service.py` 同步）speech_end 路径：
  `decode` 返回空串且 `not self.asr.is_loaded` → 发布 `asr.failed`
  （`error_code="ASR_ENGINE_UNAVAILABLE"`、`retryable=True`、error 级日志），否则照常
  `asr.final`。`is_loaded` 在 `unload_asr` 之前读取（卸载会销毁识别器，其后恒为 False）。
- `speech/client/client.py`：新增 `on_asr_failed(callback)` 注册 + `listen` 中
  `asr.failed` 事件入队分发（payload 透传事件字段）。
- `agent/protocols.py`：`SpeechProtocol` 增 `on_asr_failed`；`LoggerProtocol.log` 增
  `level: str = "info"`（纯增量默认参数）。
- `agent/context.py::log` 透传 `level`。
- `agent/orchestrator.py`：注册 `on_asr_failed`；新增 `_on_asr_failed`——error 级日志
  （error 永不抑制必推送 GUI log.entry）+ 提示走文字指令通道 + WAITING 复位回 IDLE；
  `_log` 增 `level` 透传。不触发空意图 LLM 调用与「没听清」播报（与正常空识别区分）。

未做（刻意，对齐票面口径）：不加 init 重试/退避（每语音段一次尝试不构成风暴，有日志后可
观测）；不改 `decode` 返回类型（`""` 是既有契约）；不动 `unload` 语义（05-speech.md 已定案
保留）；GUI 告警面留待后续迭代，本票只保证失败对 Agent 侧可见可排障。

## 测试结果

- ruff format --check / ruff check（CI 等效范围 src+robot_protocol+tests）：全绿
- 新增回归（先证伪后修复，走公开接口）：
  - 引擎层 `test_qwen3_asr.py::TestAsrFailureVisibility`：初始化失败可观测
    （`init_asr_engine` 返 False + `is_loaded` False）、失败留 warning 日志、`decode`
    返空串且 `is_loaded` 保持 False；
  - 服务层 `test_asr_unload_after_decode.py::TestAsrFailureVisibility`：空串 + 未加载 →
    `asr.failed`（error_code/retryable 归位）；空串 + 已加载 → 照常 `asr.final` 空串；
  - 客户端 `test_speech_client.py::test_asr_failed_dispatches_callback`：`asr.failed`
    事件分发到 `on_asr_failed` 回调；
  - 编排层 `test_agent_flow.py::TestOrchestrator::test_asr_failed_logs_error_and_returns_to_idle`：
    error 级日志留痕 + WAITING 复位 IDLE + 不播「没听清」；
  - `speech_testkit.py::FakeSpeechClient` 增 `on_asr_failed` / `emit_asr_failed`。
- CI 等效门禁全量 `tests/embodied_agent/ tests/robot_protocol/ -n 4`：1820 passed、
  17 skipped（语音模型缺失环境性跳过）、0 failed，137s。

## 遗留 / 下一步

- 部署包已同步（`deploy/linux/speech_dist/engines/qwen3_asr.py` 与
  `pc_service.py`），下次一键重推盒子即可生效。
- GUI 告警面（asr.failed 高亮/提示）留待后续 issue 迭代，本票不阻塞。

## 评审补充（PR #1281 事后双轴评审 P2/P3，2026-09-02）

PR #1281 合并后双轴评审 PASS-with-nits，本段落实其 2 项 P2 + 2 项 P3：

- P2-1 服务层顺序锁定：`test_asr_unload_after_decode.py` 的 `pipeline` fixture 令
  `unload()` 把 `is_loaded` 置 False（对齐 `Qwen3ASR.unload` 真实销毁语义），并把
  `test_normal_empty_recognition_stays_asr_final` 强化为顺序锁用例（新增
  `unload.assert_called_once()` + 卸载后 `is_loaded is False` 断言）。变异验证：
  临时把 `pc_service.py` 的 `is_loaded` 读取挪到 `unload_asr()` 之后，该用例转红
  （误发 `asr.failed`），证明确实锁住了「读取须在卸载前」不变量。
- P2-2 文档同步：`speech/AGENTS.md`「公开接口面」登记 `Qwen3ASR.is_loaded`
  只读快照（对齐 `AzureKeywordWakeWord.queue_size` 先例格式，注明须在
  `unload_asr()` 之前读取）。
- P3×2：盒端 `deploy/linux/speech_dist/pc_service.py` 补回 src 同款注释
  `# Re-enable wake word listening after processing a command`（纯注释同步）；
  `tests/embodied_agent/agent/step_testkit.py::LogRecorder` docstring 修正
  「与 LoggerProtocol 同签名」的陈旧表述（实为 3 参窄签名，不带 level）。

测试结果：`tests/embodied_agent/speech` 全绿；ruff format --check / ruff check
（CI 等效范围）全绿；全量 `tests/embodied_agent/ tests/robot_protocol/ -n 4` 其余
1820 passed / 17 skipped，唯一失败为已知既有偶发
`test_vm_client.py::TestCapture::test_capture_returns_new_image`（-n 4 下 socket
超时竞态，issue #1282 已跟踪，基线复现、与本次改动无关）。
