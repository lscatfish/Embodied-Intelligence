# eai_diag — EAI_BOX 卡死瞬间取证工具

- **创建时间**：2026-07-25
- **贡献人**：lscatfish

## 用途

语音链路"黑洞"（盒子停止响应 58~116s）复现期间，在卡死窗口内通过 SSH 采集盒子侧的地面真相，区分两类根因：

- A. bridge 进程/事件循环冻结（进程在但日志不推进、无 aplay）
- B. 盒子 ↔ PC 链路停滞（进程健康、本地日志在推进、网卡有错误/丢包）

## 功能清单

单文件工具（`main.py`，非独立包），SSH 连到 EAI_BOX 后依次采集：

- bridge 进程存活（`pgrep eai_bridge/bridge_dist`）
- systemd 用户服务状态（`eai-bridge.service`）
- 本地日志（journalctl 最近 60 行，地面真相）
- aplay 进程、残留 TTS WAV
- 内存（`free -m`）、网卡统计（`ip -s link`）
- 盒子 → PC:8765 网络连通性

## 用法

```bash
uv run python tools/eai_diag/main.py [--host 192.168.0.197] [--user lscatfish] [--password ***]
```

依赖 `paramiko`（项目主依赖，随 `uv sync` 安装）。在卡死窗口内运行才有意义；进程健康时采集结果仅作基线对照。
