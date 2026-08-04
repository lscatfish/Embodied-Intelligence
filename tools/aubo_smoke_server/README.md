# aubo_smoke_server — AUBO 机械臂冒烟服务端

- **创建时间**：2026-07-25
- **贡献人**：lscatfish

## 用途

离线联调替身：在没有真实机械臂的开发机上，完整模拟 `robot/lua/robot_tcp_server.aubo` 的 13 条命令-响应协议，供 `src/` 的 RobotClient/RobotService 与 E2E 测试对接。

## 功能清单

- **状态化 TCP 服务端**（`server.py`，asyncio，默认 :8888）：完整实现 13 条命令；运动命令瞬时落位（`speed` 仅记录不模拟耗时，耗时用 `--latency` 注入）；支持 `--error-cmd` 错误注入
- **ArmState**（`state.py`）：位姿 + IO + 四元数运算 + IK 越界检查
- **Web 控制台**（`web.py` + `static/index.html`，aiohttp，默认 :9091）：REST API（位姿/IO/预设/错误注入/延迟/命令终端/连接数）+ 单文件深色主题页面（500ms 轮询）
- **预设位姿**：`data/presets.json`（git 跟踪，Web 可编辑）

## 用法

```bash
# 经 CLI（推荐）
uv run embodied-agent debug robot

# 或直接运行
python tools/aubo_smoke_server/main.py --port 8888 --http-port 9091
```

常用参数：`--pose X,Y,Z`（启动位姿）、`--latency 秒`（运动命令响应前 sleep）、`--error-cmd CMD`（指定命令恒回 `ERROR,INJECTED`）。

协议行为必须与真实机械臂对齐（根 AGENTS.md 链路表：臂=服务端，PC=客户端，LF 分隔 ASCII）；测试通过 `sys.path.insert` 直接 import 本包。
