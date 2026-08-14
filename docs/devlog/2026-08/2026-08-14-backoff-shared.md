# 2026-08-14 指数退避收编与日志 sink 违规修复（issue #376/#420）

## 修改文件

- `src/embodied_agent/speech/backoff.py`（新增）：`Backoff` 退避节拍器（reset/bump/wait，1s 起步、翻倍、10s 封顶）
- `src/embodied_agent/speech/client.py`：`_reconnect_loop` 改用 Backoff（节拍逐位保持：等待可被打断、先等后翻倍）
- `src/embodied_agent/speech/eai_bridge.py`：`_WsLogPushSink` 三违规修复——队列空 0.1s 忙轮询改 `asyncio.Event` 事件等待、sender 任务持引用、新增 `stop()` 停止机制（退避等待可被停止信号打断）；退避改用 Backoff
- `deploy/linux/speech_dist/log_push.py`：同源铺平拷贝同步（内联退避节拍与 Backoff 默认值对齐注释；同样获得事件等待/持引用/stop）
- `src/embodied_agent/speech/AGENTS.md`：修正「log_push.py 无 src 对应文件」的文档谎言，注明同源拷贝关系与退避参数人工对齐纪律
- `tests/speech/test_backoff.py`（新增）：Backoff 翻倍/封顶/复位/wait + sink 任务引用与干净停止 + 队列空不忙转
- `docs/devlog/2026-08/2026-08-14-backoff-shared.md`（本文件）

## 功能点

- 指数退避三份手写重复（SpeechClient / eai_bridge sink / 部署孪生）收编为单一 Backoff 节拍器（部署孪生受铺平同步机制限制，内联展开 + 参数对齐注释）
- 日志推送 sink 不再忙轮询、任务可停止、进程退出干净
- **不做**（调研裁决）：TCP 冷却/单飞/半开防护不移植 WS（connect 成本与断线检测本质不同）；BridgeConnection/TcpLineClient 不碰

## 行为变化

- 重连节奏参数（1s/翻倍/10s）原样保留；SpeechClient 公开接口零变化
- sink 新增可观察行为：队列空时 CPU 不再空转；`stop()` 后 sender 干净退出（此前无停止路径）

## 测试结果

- tests/speech/ 全量：98 passed, 16 skipped（模型缺失既有跳过）
- 行为锁：test_speech_client 9 用例、test_box_log_push 2 用例、test_eai_bridge_crash_logging 2 用例断言未动全绿
- 新增 test_backoff 5 用例全绿；ruff check/format 通过

## 遗留

- 无。评审：按用户指示本票免审（小票，主会话亲自实施）。
