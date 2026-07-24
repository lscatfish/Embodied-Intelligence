# 测试目录

按功能模块划分：

| 目录 | 覆盖范围 |
|------|----------|
| `agent/` | Agent 编排流程、核心模块（config/pose/transform/intent/state） |
| `ai/` | 大模型连通性（需 LM Studio 在线） |
| `deploy/` | EAI_BOX 环境检测、部署包完整性 |
| `gui/` | 日志查看器 |
| `infra/` | 分级日志装饰器 |
| `speech/` | 语音全链路（ASR/TTS/VAD/唤醒/会话/协议/服务管理） |

## 运行

```bash
uv run pytest tests/ -v
```

需要真实模型文件的集成测试会自动跳过，无需 GPU。
