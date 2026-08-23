# 2026-08-23 speech 域插拔化治理 波 1：SpeechClient 接口化（#790）

## 背景

issue #790 是 #685（锁私有测试存量登记）绑定行长线解锁工程的 speech 域大票，拆 3 波；
本日志为**波 1：SpeechClient 接口化**。tests/AGENTS.md 核心纪律 2「断言只走公开接口」：
`test_speech_client.py`（28 处）+ `test_speech_endpoints.py`（1 处）锁死了
`SpeechClient` 的 `_stop_event/_reconnect_task/_ws/_listen/_dispatch_loop/_set_connected/
_connect_once/_tts_event/_tts_request_id/_http/_base_url` 私有面；`test_config_hot_update.py`
speech 行（~6 处）锁 `_connected/_ws/_base_url`。先例为 #779（TCP 行客户端接口化：公开化 +
构造注入 + 测试解锁 78 处）。

SpeechClient 无 deploy 副本（eai_deploy/speech_service 无同步面），零同步风险。

## 修改文件

- `src/embodied_agent/speech/client.py` — SpeechClient 接口化（additive、语义零变化）
- `tests/embodied_agent/speech/test_speech_client.py` — 28 处私有访问解锁归零
- `tests/embodied_agent/speech/test_speech_endpoints.py` — 1 处 `_base_url` → `base_url`
- `tests/embodied_agent/agent/test_config_hot_update.py` — 仅 speech 行解锁（ai/vm/robot/orch 行不动）
- `src/embodied_agent/speech/AGENTS.md` — client.py 条目补公开契约描述

## 新增/变更的功能点

### 公开只读观测（#779 同款访问器）

- `base_url`（原 `_base_url` 读）、`ws`（当前 WS 或 None）、`reconnect_pending`
  （`_reconnect_task is not None`）；既有 `is_connected` 保留

### 方法公开化（去下划线，直调点同步）

- `_listen` → `listen(ws)`：WS 事件读取 + 入队 + 断线清理
- `_dispatch_loop` → `dispatch_loop()`：顺序分发事件到业务回调
- `_set_connected` → `set_connected(connected)`：连接状态更新 + connection_change 回调
- `_connect_once` → `connect_once()`：单次建连（测试 mock 目标公开化，计入解锁）

### TTS 事件观测公开化

- `_tts_event` → `tts_event`、`_tts_request_id` → `tts_request_id`（公开名直调；
  测试读 is_set/clear、写 request_id 预置）；`wait_for_tts_done` 行为与签名不动

### 构造注入（全部带默认值，cli.py:372 构造点零改动）

- `http_client=None`：None 走内部现行为建 httpx 异步客户端；测试注入受控 fake
  （替代测试直改 `_http.post`）
- `reconnect_backoff_s=None`：重连退避等待覆盖（测试注入 0 免真实指数退避，
  替代测试替换 `_stop_event.wait`；None 用 `Backoff` 节拍）

### 保持私有不动

`_base_url/_ws/_http/_connected/_listen_task/_dispatch_task/_stop_event/_reconnect_task/
_reconnect_lock/_dispatch_queue/_enqueue_event/_close_ws/_reconnect_loop` 及回调表。

## 测试解锁（三文件 speech 相关生产 `._` 计数归零）

- `test_speech_client.py`：`listen`/`dispatch_loop`/`set_connected`/`connect_once` 公开直调；
  `patch.object(client, "connect_once", ...)` 公开 mock；`_ws` 写预置改经 `listen(ws)` 直传
  FakeWS 或 `websockets.connect`（I/O 边界）+ `connect_once` 公开驱动；`_stop_event` 替换
  改构造 `reconnect_backoff_s=0`；`_reconnect_task` 断言改 `reconnect_pending`；
  `tts_event`/`tts_request_id` 公开名；`_http` 直改改 `http_client` 注入
- `test_speech_endpoints.py`：`client.base_url` 只读断言
- `test_config_hot_update.py`：speech 两用例改经 `connect_once` + `websockets.connect` 伪
  WS 公开驱动预置旧连接（新增测试侧 `_StickyWS` 伪件，仅本文件 speech 段用）；其余
  ai/vm/robot/orch 行原样（agent 域大票第二波处理）

## 行为锁对账（敏感度不降）

- ⑤TTS request_id 精确匹配：迟到的 stale finished 不解锁（`test_tts_finished_stale_does_not_unblock`）、
  匹配才置位（`test_tts_finished_matches_request_id`）——保持
- ⑤cancelled 无条件解锁（`test_tts_cancelled_always_unblocks`）——保持
- ⑤5xx/不可达不白等（`test_speak_http_error_does_not_hang` / `test_speak_does_not_raise_when_service_down`）——保持
- 换址触发重连 + 同址 noop（`test_config_hot_update` 两用例，且升级为真实关连接验证）——保持
- 重连循环失败重试直到成功、首连失败也起后台任务——保持

## 测试结果

- 改动三文件 24 passed（speech_client 9 + endpoints 5 + config_hot_update 10）
- 交付前全量 `uv run pytest tests/ -v`：见交付验证

## 遗留问题或下一步计划

- 波 2（SpeechPipeline 双副本 + 音频面）与波 3（C 类 + manager 实例私有）由其他代理施工
- `test_config_hot_update.py` 非 speech 行（ai/vm/robot/orch 共 18 处）留给 agent 域大票，
  两票对该文件波次内不并行

## 评审打回收尾（2026-08-23 双轴评审）

0 blocker / 1 major / 4 minor，收口修复：

- **修 Spec major**：`tests/embodied_agent/agent/test_core_modules.py:306/312/313` 直读
  `SpeechClient._base_url`（3 处、2 用例，#790 扫描遗漏的 client 域残留）改走 `base_url`
  property；白名单扩面 3 行（主代理授权），该文件其余行不动
- **修 Spec minor**：`reconnect_pending` docstring 与实现对齐（"任务是否已创建"）；
  `ws` property 补返回类型标注 `-> ClientConnection | None`（websockets 16 实际返回类型，
  新增 `from websockets.asyncio.client import ClientConnection`）
- **修 Standards minor**：`test_reconnect_loop_retries_until_success` docstring 注明依赖
  `reconnect_backoff_s=0` 高频轮询前提
- **登记不修 Standards minor**：`_StickyWS`/`FakeWS` 收敛 `speech_testkit` 留待波 2
  SpeechPipeline 再引入 WS 伪件时统一（后续波/债务）

验证（触达范围）：`pytest tests/embodied_agent/speech/test_speech_client.py
tests/embodied_agent/agent/test_core_modules.py` = 45 passed；`ruff check src/ tests/` 全绿。
