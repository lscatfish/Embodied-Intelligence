# vm_tcp_test

VisionMaster TCP 协议全面测试工具。

## 基本信息

- 创建时间：2026-07-25
- 创建人：lscatfish
- 维护人：lscatfish

## 功能

- 六色命令测试（RED/ORANGE/YELLOW/GREEN/BLUE/PURPLE）
- 边界输入测试（空 CRLF、完全空、非法命令、旧 B_ 前缀、小写、带空格、无 CRLF）
- 同连接连续请求测试（验证连接复用）
- 非法命令后恢复测试（验证连接不被断开）

## 用法

```bash
python tools/vm_tcp_test/main.py [--host 192.168.0.200] [--port 8000]
```

## 预期结果

- 合法颜色 → `BRANCH;<COUNT>;<COLOR>;(X;Y;ANGLE)...;\r\n`
- 无匹配 → `BRANCH;0;<COLOR>;;\r\n`
- 非法命令 → `ERROR;0;<CMD>;\r\n`
- 无 CRLF / 空请求 → 超时（VM 不响应）
