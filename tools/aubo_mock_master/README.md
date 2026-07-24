# aubo_mock_master

模拟 PC 总控服务端，供 AUBO 机械臂 Lua 脚本协议调试。

## 基本信息

- 创建时间：2026-07-22
- 创建人：雷轶雄（PR#5 feature-aubo-arm-control）
- 维护人：lscatfish（2026-07-24 适配异步新架构）

## 功能

- 监听 TCP 8888 端口，模拟 PC 总控（服务端）
- 接收 AUBO 臂发来的 `CAPTURE,<id>` 请求，回复 `TASK,<id>,<pick_xyz>,<place_xyz>`
- 接收 `DONE,<id>` 确认，接收 `ALL_DONE` 结束会话
- 支持配置 6 个固定测试坐标（Base 坐标系，米/弧度）
- 可配置任务数量（默认 6）

## 用法

```bash
python tools/aubo_mock_master/main.py
```

## 协议

LF 分隔 ASCII，臂=客户端，PC=服务端。
