# 测试目录

按功能模块划分：

| 目录 | 覆盖范围 |
|------|----------|
| `agent/` | Agent 编排流程、核心模块（config/pose/transform/intent）、机械臂 client/service/全局操作租约、VM 协议与客户端、六自由度放置校正数学与会话、AUBO/VM 冒烟服务 |
| `ai/` | 大模型连通性（`test_ai_live` 需 LM Studio 在线，`test_ai_mock` 离线） |
| `cli/` | 命令行服务入口（test_serve_browser） |
| `data/` | 测试数据集（issue141/pack2_task1/pack4_task2） |
| `deploy/` | EAI_BOX 环境检测、部署包完整性与部署器 |
| `gui/` | Web 路由、日志查看器/心跳/可见性、预检、服务状态、放置校正与航点区域接口 |
| `infra/` | 分级日志装饰器等基础设施 |
| `speech/` | 语音全链路（ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理） |
| `vision/` | 视觉链路（OpenCV 检测、Homography schema v2、VM 适配、后端协议、多采样） |
| `net/` | TCP 行协议客户端 |
| `debug/` | 调试路由（机械臂调试接口） |
| `e2e/` | 端到端冒烟（装配流程） |
| `replay/` | 回放式测试管线（实测数据解析器的快照→时间线接缝测试） |

目录与约定详情以 tests/AGENTS.md 为准。

## 运行

```bash
uv run pytest tests/ -v
```

需要真实模型文件的集成测试会自动跳过，无需 GPU。
