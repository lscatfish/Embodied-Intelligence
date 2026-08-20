# 测试目录

按 src 三大顶层包分块：`embodied_agent/`（内部按功能模块分子目录）、`simulator/`、`robot_protocol/`

| 目录 | 覆盖范围 |
|------|----------|
| `embodied_agent/` | Agent 主控全量测试，内部按功能模块分子目录（见下表各行） |
| `embodied_agent/agent/` | Agent 编排流程、核心模块、机械臂 client/service、六自由度放置校正、AUBO/VM 冒烟服务 |
| `embodied_agent/ai/` | 大模型连通性（`test_ai_live` 需 LM Studio 在线，`test_ai_mock` 离线） |
| `embodied_agent/cli/` | 命令行服务入口（test_serve_browser） |
| `embodied_agent/data/` | 测试数据集（issue141 照片、kws_samples 唤醒词样本、pack4_task2 检测回归照片集；e2e 回放数据集待新采，#573/#590） |
| `embodied_agent/debug/` | 调试路由（机械臂调试接口） |
| `embodied_agent/deploy/` | EAI_BOX 环境检测、部署包完整性与部署器 |
| `embodied_agent/e2e/` | 端到端冒烟（装配流程） |
| `embodied_agent/gui/` | Web 路由、日志查看器/心跳/可见性、预检、服务状态、放置校正与航点区域接口 |
| `embodied_agent/infra/` | 分级日志装饰器与 lm_studio 锁 |
| `embodied_agent/net/` | TCP 行协议客户端 |
| `embodied_agent/replay/` | 回放式测试管线（实测数据集的快照→时间线接缝测试） |
| `embodied_agent/speech/` | 语音全链路（ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理） |
| `embodied_agent/vision/` | 视觉链路（OpenCV 检测、Homography schema v2、VM 适配、后端协议、多采样） |
| `simulator/` | 仿真世界模型测试（原 tests_simulator/ 并入，issue #528；详见 tests/simulator/README.md） |
| `robot_protocol/` | robot_protocol 中立协议底座直测（pose 姿态数学 + RobotPose 序列化/挡位归一化） |

目录与约定详情以 tests/AGENTS.md 为准。

## 运行

```bash
uv run pytest tests/ -v
```

需要真实模型文件的集成测试会自动跳过，无需 GPU。
