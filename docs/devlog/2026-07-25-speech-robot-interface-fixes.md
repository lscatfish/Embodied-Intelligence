# 2026-07-25 语音/机器人 agent 接口审查修复 + 启动指南重构

分支：`fix/speech-robot-interfaces`（基于 main，PR#19 合并后）

## 背景

对 `speech/client.py`（语音 agent 接口）与 `robot/client.py` + Lua 脚本（机器人 agent 接口）
做专项审查，并确认连接方向决策：**机器人做 TCP 服务端**（PC 主动连臂）。

## 审查发现与修复

### 语音接口（speech/client.py）

| # | 问题 | 修复 |
|---|------|------|
| S1 | `speak`/`speak_file` 不检查 HTTP 状态：4xx/5xx 时不报错也不说话，`wait_for_tts_done` 白等 30s | 非 2xx 记 error 日志 + 立即置位 `_tts_event` |
| S2 | `_tts_event` 不关联 request_id：任何（含上一段迟到的）`tts.finished` 都解开等待 → 串话 | speak 记录 `request_id`，`tts.finished` 仅 `session_id` 匹配才置位；`tts.cancelled` 无条件置位 |
| S3 | `wait_for_asr` 死代码且"先清事件"语义有竞态 | 删除（ASR 走回调驱动） |
| S4 | 每次播报新建 `httpx.AsyncClient` | 复用单一实例，`disconnect` 时关闭 |

- `tools/speech_mock`：事件字段 `type` → `event`（与 pc_service/SpeechClient 对齐），
  TTS 的 `session_id` 回显请求方 `request_id`（此前 mock 的事件客户端一个都认不出）。

### 机器人接口（robot/client.py + Lua）

| # | 问题 | 修复 |
|---|------|------|
| R1 | client 模式惰性重连在锁外，并发命令可能双重连接（泄漏 socket） | 重连挪进 `_cmd_lock` 内 |
| R5 | Lua 回 `ERROR,*`（IK_FAIL/BAD_ARGS/UNKNOWN_CMD）只映射成 `False`，抓放序列带病继续 | 新增 `RobotCommandError`，非 OK 响应一律抛出 |
| — | 连接方向决策：**机器人做 TCP 服务端** | 默认 `ROBOT_MODE=client`；`command_server_listen.aubo` → `robot_tcp_server.aubo`（重命名）；删除 `command_server.aubo`（tcp.client 备用脚本）；Lua 加断线重等循环（PC 断开后自动等待重连） |

- 测试桩教训：Python 3.12+ `asyncio.Server.wait_closed()` 会等活跃连接关闭，
  FakeLuaServer 停服务前必须先主动断开所有连接，否则测试挂死。

### 文档

- 新增 `docs/环境准备.md`（uv/依赖/Node/LM Studio/语音模型/网络拓扑），从启动指南拆出。
- 重写 `docs/启动指南.md`：机器人模式反转（Step 5 用 `robot_tcp_server.aubo`，PC 主动连臂）；
  语音接口列表补 `/v1/tts/cancel`；EAI_BOX bridge 为现行方案（已在真机验证）；
  Mock 调试改为现役工具（vm_smoke_server / speech_mock），标注 aubo_mock_* 为旧协议勿用；
  修正测试路径与 stale 内容；比赛日流程加入校核页步骤。
- `docs/design/04-robot.md`：连接模式表更新（client 默认 + ERROR 抛异常）。
- AGENTS.md：链路表（臂=服务端）、RobotClient 职责行更新。

## 修改文件

- `src/embodied_agent/robot/client.py`、`robot/lua/robot_tcp_server.aubo`（改名+重等循环）、
  删 `robot/lua/command_server.aubo`、`config.py`（robot_mode 默认 client）
- `src/embodied_agent/speech/client.py`、`tools/speech_mock/main.py`
- 测试：新增 `tests/agent/test_robot_client.py`（4 条）；`tests/speech/test_speech_client.py`（+5 条）
- 文档：`docs/环境准备.md`（新）、`docs/启动指南.md`、`docs/design/04-robot.md`、`AGENTS.md`

## 测试结果

- 全量：`uv run pytest tests/ tools/` —— **197 passed, 2 skipped**。

## 遗留

- `robot_tcp_server.aubo` 的断线重等循环需上机验证（AUBO PE 实机）。
- server 模式（PC 监听）无现役 Lua 脚本，仅保留接口。
- request_id 匹配修复后建议做一轮真机连续播报回归（语音全链路此前已在 EAI_BOX 两轮验证）。
