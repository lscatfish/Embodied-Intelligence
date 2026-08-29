# tests/embodied_agent/vision/vm/ — VM 后端协议栈测试（镜像 src vision/vm/）

覆盖 VmClient、检测适配器、断线重连与协议策略；无需真机，服务端复用 tools vm_smoke_server（按文件路径加载），颜色符号复用 vision/color_testkit。

## 文件词典

- `test_vm_adapter.py` — `VmDetectAdapter` 隔离单测：VM 相机系 mm → 绝对坐标米解算；detect(color, waypoint, capture_pose, plane) 输出世界系 VisionObject（x/y/z 米、angle 度逆时针正），相机→吸盘平移来自 N 点标定配置。
- `test_vm_client.py` — `VmClient` ↔ vm_smoke_server 集成（协议 V2.0 全链路）：裸颜色检测（多点/零结果）、中文颜色、CAPTURE 拍照取新图、FAILED 报错、PING 探活。
- `test_vm_protocol.py` — VM 协议 V2.0 策略层：检测请求拼装、响应解析（含 ERROR 弱匹配）、CAPTURE 弱解析（FAILED 报错、其余视为成功）、协议工厂。
- `test_vm_reconnect.py` — `VmClient` 断线重连：连接丢失后自动重连恢复、无服务端时报连接错误。

---
写/改测试前先读 [`tests/AGENTS.md`](../../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
