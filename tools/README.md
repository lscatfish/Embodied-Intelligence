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
|------|------|------|
| `aubo_smoke_server/` | AUBO 机械臂状态化 TCP 冒烟服务端（asyncio，全协议 + Web 控制页） | lscatfish |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 | lscatfish |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（V2.0 协议，--region 定区域；支持从 `replay_parser` 测试集装载回放池，按时间线事件序喂图并携带点位归属） | lscatfish |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） | lscatfish |
| `eai_diag/` | EAI_BOX 卡死瞬间取证（SSH 采集进程/日志/网络/内存证据；单文件工具） | lscatfish |
| `benchmarks/` | 一次性基准脚本（如 tts_cpu_vs_gpu.py），非独立包、无 README | lscatfish |
| `replay_parser/` | 实测数据快照解析器（issue #171）：解析 logs/ 主日志，关联照片 / CAPTURE / 点位 / 标定文件，输出结构化时间线 | lscatfish |
| `place_verify/` | 放置后复检测量工具（issue #258）：执行端误差量化，往返循环复检，槽内/空区分组统计；落盘 `data/place_verify/` | lscatfish |
| `vision_error/` | 视觉误差测量工具（issue #255/#257）：自一致性测量（网格走位六色同帧采样）+ 离线重算算法 A/B 对比；落盘 data/vision_error/ | lscatfish |
| `robot_replay/` | 机器人运动命令序列回放工具：从 timeline.json 提取机械臂命令序列，经 TCP 8888 重放给 VM 上的 Lua robot_tcp_server.aubo（仿真复现） | lscatfish |

各工具的用法见其自身 README.md。
