# tests/embodied_agent/vision/vm/ — VM 采图链路测试（镜像 src vision/vm/）

覆盖 VmClient 采图（CAPTURE/等新图/FAILED 回执）、断线重连与协议策略（采图段）；无需真机，
服务端复用 tools vm_smoke_server（按文件路径加载）。VM 颜色检测协议测试与 `test_vm_adapter.py`
已随 issue #1333 退役删除。

## 文件词典

- `test_vm_client.py` — `VmClient` ↔ vm_smoke_server 集成（采图链路）：CAPTURE 拍照取新图（含 mtime 反序竞态）、FAILED 报错、回执成功不落盘、PING 探活（复用业务连接/半开揭穿）。
- `test_vm_protocol.py` — VM 协议 V2.0 策略层（采图段）：CAPTURE 弱解析（FAILED 报错、其余视为成功）、协议工厂。
- `test_vm_reconnect.py` — `VmClient` 断线重连：CAPTURE 恢复验证自动重连、无服务端时报连接错误。

---
写/改测试前先读 [`tests/AGENTS.md`](../../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
