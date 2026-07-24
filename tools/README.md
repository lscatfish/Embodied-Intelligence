# 工具目录

每个工具独立成包：

```
<工具名>/
├── __init__.py
├── main.py          # 工具主入口
├── README.md        # 工具说明（创建时间、功能、作者）
└── tests/           # 该工具的测试（无测试则不创建）
```

## 工具列表

| 包名 | 用途 | 作者 |
|------|------|------|
| `aubo_mock_master/` | 模拟 PC 总控服务端（监听 8888），供 Lua 脚本协议调试 | 雷轶雄（PR#5），lscatfish 适配新架构 |
| `aubo_mock_client/` | 模拟 AUBO 机械臂 TCP 客户端，连接 Agent 联调 | lscatfish |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 | lscatfish |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） | lscatfish |

## 用法

```bash
# 模拟 AUBO 臂连接 Agent（需先启动 Agent）
python tools/aubo_mock_client/main.py --server 127.0.0.1 --port 8888

# 启动语音 mock
uv run uvicorn tools.speech_mock.main:app --host 0.0.0.0 --port 8765

# 生成语音资源
python tools/speech_assets/main.py

# VM TCP 协议测试
python tools/vm_tcp_test/main.py --host 192.168.0.200 --port 8000
```
