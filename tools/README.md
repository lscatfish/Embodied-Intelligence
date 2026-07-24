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
| `aubo_mock_master/` | 模拟 PC 总控服务端（监听 8888），供 Lua 脚本协议调试 | 雷轶雄、lscatfish |
| `aubo_mock_client/` | 模拟 AUBO 机械臂 TCP 客户端，连接 Agent 联调 | lscatfish |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 | lscatfish |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（V2.0 协议，--region 定区域） | lscatfish |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） | lscatfish |

各工具的用法见其自身 README.md。
