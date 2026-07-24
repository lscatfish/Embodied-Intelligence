# 工具目录

按功能模块划分：

## robot/ — 机械臂相关

| 文件 | 用途 | 作者 |
|------|------|------|
| `aubo_mock_master_server.py` | 模拟 PC 总控服务端（监听 8888），供 Lua 脚本协议调试 | 雷轶雄（PR#5），lscatfish 适配新架构 |
| `aubo_client.py` | 模拟 AUBO 机械臂 TCP 客户端，连接 Agent 联调 | lscatfish |

## speech/ — 语音相关

| 文件 | 用途 | 作者 |
|------|------|------|
| `speech_server.py` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 | lscatfish |
| `generate_speech_assets.py` | 批量生成预合成 TTS 语音文件 | lscatfish |

## 用法

```bash
# 模拟 AUBO 臂连接 Agent（需先启动 Agent）
python tools/robot/aubo_client.py --server 127.0.0.1 --port 8888

# 启动语音 mock
uv run uvicorn tools.speech.speech_server:app --host 0.0.0.0 --port 8765

# 生成语音资源
python tools/speech/generate_speech_assets.py
```
