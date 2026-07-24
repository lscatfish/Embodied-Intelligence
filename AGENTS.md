# AGENTS.md

This file provides guidance to the AI agent when working with code in this repository.

## 语言与风格

- 所有输出、代码注释、commit message 使用中文。
- Ruff 配置：line-length=120，target py310，lint select E/F/I/N/W。

## 开发命令

> **强制规则：本项目只能使用 `uv` 管理 Python 环境和依赖。**
> 禁止使用 `pip install`、`conda`、`virtualenv`、`poetry` 等任何其他包管理器。
> 所有 Python 命令必须通过 `uv run` 执行，不得直接调用系统 Python 或手动激活 venv 后裸跑。

> **⚠️ 禁止裸跑 `uv sync`（不带 `--extra`）。** uv 是声明式的，裸 `uv sync` 会把
> `speech`/`dev` 可选依赖（uvicorn、onnxruntime-gpu、sherpa-onnx 等）当作不在同步目标里而**卸载**，
> 导致 `serve` 报 `No module named 'uvicorn'`、speech 测试因 onnxruntime 缺失而崩。
> **新增依赖后也必须带全 extras 重新同步**：`uv sync --extra speech --extra dev`。
> 若不慎裁掉，用 `uv sync --extra speech --extra dev` 恢复；onnxruntime 版本错配时加 `--reinstall-package onnxruntime-gpu`。

```bash
# 安装依赖（唯一方式）
uv sync --extra speech --extra dev

# 运行测试
uv run pytest tests/ -v

# Lint
uv run ruff check src/ tests/

# 格式化
uv run ruff format src/ tests/

# 运行 CLI
uv run embodied-agent --help
```

## 架构概览

PC 主控通过 TCP/WebSocket 连接所有外设模块：

| 链路 | 端口 | 协议 | 角色 |
|------|------|------|------|
| AUBO 机械臂 ↔ PC | 8888 | LF 分隔 ASCII | 臂=客户端, PC=服务端 |
| PC ↔ VisionMaster | 8000 | CRLF 分隔 ASCII | PC=客户端, VM=服务端 |
| EAI_BOX ↔ PC | 8765 | WebSocket (JSON+PCM) | 盒子=客户端, PC=FastAPI 服务端 |

- 协议详情见 `/protocol` skill 或 `hardware_refs/aubo_pe/README.md`、`hardware_refs/VisionMaster/tools/README.md`。
- EAI_BOX 只做音频采集/播放，所有 AI 推理（唤醒、VAD、ASR、TTS）在 PC 端完成。

## 重要约束

- **排除 `hardware_refs/aubo_dev/`**：该目录是旧版 HTTP 协议实现，已 gitignore，不要参考或修改。
- **所有的网络服务都要对标交换机**：PC 与 AUBO 机械臂、VisionMaster、EAI_BOX 等硬件通信时，优先使用有线以太网/交换机所在网卡的 IP。自动获取本机 IP 时，必须优先选择有线接口（如 `以太网`、`Ethernet`、`eth*`），其次才是无线（`WLAN`、`Wi-Fi`、`wlan*`），并过滤掉虚拟/VPN/回环地址。最终用户仍可手动覆盖。
- **无现场网络**：比赛现场不提供网络，大模型可用本地或云端 API 但需自备网络。
- 源码在 `src/embodied_agent/`，hatchling 构建，入口 `embodied_agent:cli`（Click）。
- 测试中需要真实模型文件的集成测试会自动跳过，无需 GPU 即可跑单元测试。

## 安全规则（严格执行）

- **禁止过多兜底机制**：不要写层层 fallback/try-except 嵌套。错误该抛就抛，该停就停。过度兜底会掩盖真实问题。
- **禁止删除系统文件**：不得删除机器人系统文件、VM 配置文件、模型文件、.env 等。删除操作一律先确认。
- **禁止高危操作**：不得执行 `rm -rf`、`git push --force`、格式化磁盘、覆盖未提交代码等不可逆操作。
- **已有业务逻辑非必要不重构**：已测试通过的模块（speech、hardware_refs/aubo_pe Lua）不要动，除非明确要求。
- **前后端通信必须严格对应**：API 路径、字段名、事件名必须前后端一致，改了后端必须同步前端。

## 开发日志

每次开发会话必须在 `docs/devlog/` 下创建或追加日志文件，命名格式：`YYYY-MM-DD-<主题>.md`。

日志内容至少包含：
- 本次修改了哪些文件
- 新增/变更的功能点
- 测试结果（通过/失败/跳过）
- 遗留问题或下一步计划

> 开发日志是项目交付物的一部分，不得省略。

## 待完成项

- [x] 前端架构约定（Vue 3 + Vite + npm，组件化拆分）
- [ ] 虚拟 IP 测试方案完善（mock 服务已写，需集成到 pytest 测试流程）
- [ ] 九点标定脚本（用户后续实现）
- [ ] Lua 脚本重写（命令-响应模式）

## 补充说明

- 可在子目录放置 `AGENTS.md` 提供模块级指导（自动加载）。
- 可创建 `AGENTS.local.md` 存放个人本地配置（不提交版本控制）。
