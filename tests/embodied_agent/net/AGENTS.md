# tests/embodied_agent/net/ — 网络底座契约测试

`embodied_agent/net` 共性网络设施（L1：起真实 asyncio TCP 服务端 / 只伪造 HTTP 边界，断言只走公开接口）。

## 文件词典

- `__init__.py` — 测试包标记。
- `tcp_line_testkit.py` — 假 TCP 行协议服务端单一事实源（issue #1297）：`FakeLineServer` 句柄（生命周期/端口/close 取消挂起 handler）+ 行回显（HOLD 挂起/首连即断）、延迟断开、读一行后挂起、持连接探活、拒连端口；net/agent/vision 测试树复用（经 `sys.path.insert`），不再各自手写 `asyncio.start_server` 循环。
- `test_http_factory.py` — HTTP 客户端工厂：共享 SSLContext 只建一次（lru_cache）、工厂构造走共享路径显著提速、timeout/verify 等参数透传。
- `test_speech_endpoints.py` — 语音服务端点值对象行为锁：默认端点值、端口单源于 net 常量、location→URL 映射、`AppConfig.speech_url` 默认 PC 本机端点（drift 修复锁）、SpeechClient 默认 base_url 对齐。
- `test_tcp_line_client.py` — `TcpLineClient` 基类契约（真实 TCP 服务端）：send_command 一问一答、锁内惰性重连、连接冷却状态机（可拨时钟越过冷却）、模板探活（复用业务连接/2s 封顶/失败断开）、deadline 覆盖全链。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
