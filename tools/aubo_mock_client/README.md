# aubo_mock_client

模拟 AUBO 机械臂 TCP 客户端，连接 Agent 进行联调。

## 基本信息

- 创建时间：2026-07-23
- 创建人：lscatfish（feat: 实现 Agent 系统核心模块）
- 维护人：lscatfish

## 功能

- 作为 TCP 客户端连接 Agent（PC 服务端 8888 端口）
- 模拟完整任务流程：发送 `CAPTURE,<id>` → 等待 `TASK` 回复 → 模拟运动 1s → 发送 `DONE,<id>`
- 循环执行 N 个任务（默认 6），最后发送 `ALL_DONE`
- 支持命令行参数指定服务端地址和端口

## 用法

```bash
# 需先启动 Agent（uv run embodied-agent serve）
python tools/aubo_mock_client/main.py --server 127.0.0.1 --port 8888
```

## 协议

LF 分隔 ASCII，臂=客户端，PC=服务端（命令-响应模式）。
