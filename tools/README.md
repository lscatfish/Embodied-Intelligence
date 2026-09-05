# 工具目录

## 组织方式

每个工具独立成包，包名即工具名：

```
tools/<工具名>/
├── __init__.py
├── main.py          # 主入口
├── README.md        # 创建时间、功能清单、作者、用法
└── tests/           # 该工具的测试（无测试则不创建）
```

- 新增工具必须附带 README.md，记录创建时间、所有功能、所有贡献人、用法。
- 工具间不互相 import；共享逻辑提到 src/ 里。

## 工具列表

| 包名 | 用途 | 作者 |
| ------ | ------ | ------ |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 | lscatfish |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（V2.0 协议，--region 定区域；含 CAPTURE 拍照与 HTTP 自定义图像池） | lscatfish |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） | lscatfish |
| `optix_probe/` | #914/#924 OptiX 生产 wheel 正式测量 harness（六色 + 200ms 门槛；native 实现在 `native/simulator_optix/`） | lscatfish |
| `acceptance/` | 任务二装配异常注入与 Debug 证据采集工具（#1403/#1341：九场景自动注入、公开事件触发、证据目录与结构化报告、运行保护）；meta 面 CLI 入口 `tools/acceptance/README.md`、agent 面约束见 `tools/AGENTS.md` | lscatfish |
| `benchmarks/` | 一次性基准脚本（如 tts_cpu_vs_gpu.py），非独立包、无 README | lscatfish |

各工具的用法见其自身 README.md。
