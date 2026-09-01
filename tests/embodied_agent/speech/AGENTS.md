# tests/embodied_agent/speech/ — 语音全链路测试

覆盖 PC 服务管线（唤醒/VAD/ASR/TTS/会话/HTTP）、盒子端推理管线与日志推送、EAI 音频桥接、客户端重连与服务管理。模型文件类用例为环境在线性 skipif（依赖资源注释登记）；引擎 mock 与模型占位走 conftest 共享 fixture。

## 文件词典

- `__init__.py` — 测试包标记。
- `conftest.py` — 共享 fixture：`dummy_speech_config`（dummy 模型占位文件的 SpeechConfig）+ `engine_env`（SpeechPipeline 4 引擎 mock + 事件总线，按 "wake"/"asr"/"tts"/"session" 索引，patch 随 fixture 生命周期生效）。
- `speech_testkit.py` — 语音客户端替身单一事实源：`FakeSpeechClient`（auto_finish 可控节奏、emit_wakeup/emit_asr 驱动事件链、calls/spoken/files 留痕、cancel 计数），供 announcer 单测、agent 流程/step 装配、e2e 联动复用，可子类化覆盖时序；语音客户端 mock 一律复用此类，不各自复刻。
- `test_announcer.py` — `Announcer`（播报唯一入口）性质锁：FIFO 串行零重叠、打断清队列掐在途、语音离线不阻塞不堆积、播报失败不卡队列、wait_idle 收口；替身复用 speech_testkit。
- `test_asr_debug_dump.py` — ASR 调试音频转储（取证开关）：VAD 段写标准 16bit 单声道 wav（PC/盒子分别解码对比用），默认关闭、越界幅值裁剪。
- `test_asr_unload_after_decode.py` — ASR 解码后先卸载模型再返回结果：卸载阻塞只表现为识别变慢，不再卡死 TTS/播报。
- `test_audio_io.py` — `AudioIO` 播放回调/清空播放 + `CaptureAudioIO` 配置存取。
- `test_azure_wakeup.py` — Azure 关键词唤醒引擎：检出/未检出、流写阻塞不冻结主循环、feeder 投递排队 PCM、close 在 feeder 持锁阻塞时及时返回。
- `test_backoff.py` — `Backoff` 节拍器（间隔推进/重置）+ `_WsLogPushSink` 停止机制生命周期。
- `test_box_log_push.py` — 盒子端日志推送组件：队列 + 独立 sender 任务，断线不阻塞主循环。
- `test_box_speech_pipeline.py` — 盒子端推理管线（铺平包 sys.path 引入、引擎全 mock）：本地 TTS 播放路径 + 唤醒→VAD→ASR→TTS 事件链，只断外部行为。
- `test_eai_bridge.py` — EAI 音频桥接：playing 快照只读、`AplayPlayer` 缓冲/取消/mock aplay 完成路径。
- `test_eai_bridge_crash_logging.py` — run_eai_bridge 崩溃捕获：未处理异常 → logger.exception → re-raise（进日志推送可取证）；KeyboardInterrupt 不算崩溃。
- `test_gap_attribution.py` — gap 日志归因：重连后首包不计 gap、连接内 gap>0.5 标"连接内卡顿"；假时钟注入控制块间间隔。
- `test_health_probe.py` — 语音服务 /health 就绪探针判定逻辑行为锁（只伪造 httpx I/O，措辞与解析走生产实现）：同步/异步探针与 make_speech_probe 装配。
- `test_kws_wakeup.py` — KwsWakeWord 真实模型 + 仓库 kws 样本：模型依赖用例按模型缺失 skip（守卫收窄到真需模型用例，issue #1139），纯逻辑契约（文件名/精度 ValueError/缺模型 FileNotFoundError/required 结构）无条件跑；覆盖模型文件在位、process 接口、检出/冷却/防污染 reset、引擎工厂按参数分桶共享构造。
- `test_loop_watchdog.py` — 循环看门狗：健康心跳记日志、循环冻结时 faulthandler C 定时器 dump 全线程栈。
- `test_pc_service_http.py` — PC 语音服务 HTTP：/health 就绪与未就绪、/tts 返回响应、audio_bridge 收 PCM/hello。
- `test_pc_service_logging.py` — run_pc_service loguru sink 配置：stderr 只留 WARNING+（console 捕获文件回归取证本位）、INFO+ 落 speech_*.log；文件 sink 失败不致命。
- `test_piper_tts.py` — Piper TTS 合成（模型路径环境变量守卫，#686 登记）。
- `test_playback_send.py` — 播放发送层：PCM 分片、单次 send 超时、整段重发（最多 3 次）、失败兜底。
- `test_protocol.py` — 协议消息模型：AsrRequest 默认值、AgentEvent 唤醒事件、PlaybackControl 取消。
- `test_qwen3_asr.py` — Qwen3-ASR 解码（模型路径环境变量守卫，#686 登记）。
- `test_session.py` — `RealtimeSession`：reset 清状态、静音保持、语音起点/终点判定。
- `test_speech_client.py` — `SpeechClient` 断线自动重连：连接失败起重连循环直至成功、listen 断线标记、speak 服务不可用不抛、ASR 事件回调分发、TTS 完成按 request_id 配对（stale 不放行、cancel 总放行）。
- `test_speech_service_manager.py` — 本地语音服务管理器：cwd 仓库根、端口已占用/缺 uv/早退报错、启动命令拼装、stop 终止与击杀、按端口找 PID 容忍 GBK 坏字节、状态探测。
- `test_vad.py` — SileroVAD 状态形状与调用返回概率。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
