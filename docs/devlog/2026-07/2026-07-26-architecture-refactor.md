# 2026-07-26 架构重构（6 项模块深化）

## 背景

基于 `improve-codebase-architecture` 审查，对 `src/embodied_agent/` 执行 6 项结构调整。
分支：`feature/next-module`，基于 `chore/setup-agent-skills-config`（PR #26）。

## 修改文件

| 提交 | 变更 |
|------|------|
| C6 | 新增 `agent/protocols.py`；改 `agent/context.py`（object → Protocol） |
| C4 | `gui/waypoint.py` → `robot/waypoint.py`；改 `robot/service.py`、`gui/server.py`、2 个测试 |
| C2 | 新增 `speech/bridge.py`；改 `speech/pc_service.py`（委托 BridgeConnection） |
| C3 | 改 `gui/server.py`（+facade 方法）、`gui/routes.py`（消除 `_orchestrator` 穿透） |
| C5 | `agent/context.py` 删 `apply_config`；`agent/orchestrator.py` 加 `apply_config`；改测试 |
| C1 | `gui/{eai_deploy,speech_service,env_file,host_info}.py` → `gui/ops/`；改 cli/routes/tests |

## 功能点

1. **C6 Protocol 类型**：`AgentContext.speech/gui/logger` 从 `object` 改为 `SpeechProtocol`/`GuiProtocol`/`LoggerProtocol`（structural typing，零运行时开销），IDE 可补全、重构有编译器保护。

2. **C4 依赖倒置修正**：`WaypointManager` 是机器人点位持久化，从 `gui/` 移至 `robot/`。`robot/service.py` 不再穿越 GUI 层导入。

3. **C2 BridgeConnection 提取**：从 662 行 `pc_service.py` 单体中提取传输可靠性逻辑到 `speech/bridge.py`（WS 生命周期 + 16KB 分片 + 5s 超时 + 3 次重发 + seq 追踪）。SpeechPipeline 通过 `bridge_ws` 属性和 `_send_pcm_to_bridge` 保持向后兼容。

4. **C3 GuiServer facade**：新增 `agent_running`/`get_state`/`apply_config`/`robot_get_pose`/`robot_move_to`/`handle_text_command`/`handle_stop`/`get_context`/`get_transform_offset` 方法。`routes.py` 不再直接访问 `gui._orchestrator.ctx.*`（10+ 处穿透归零）。

5. **C5 apply_config 移位**：热更新编排（知道每个服务的重载语义）从数据容器 `AgentContext` 移至协调层 `AgentOrchestrator`。Context 回归纯数据。

6. **C1 gui/ops 拆分**：运维自动化（SSH 部署、进程管理、.env 编辑、网卡枚举）拆入 `gui/ops/` 子包。`gui/` 根只保留 web 基础设施（server/routes/logger/log_*/debug_routes）。

## 测试结果

- 284 passed, 6 skipped（全量，每步验证）
- ruff check 通过（import 排序已修复）
- 运行时验证：`/api/eai_box/env` 500 已修（env_file.py 路径）

## 设计原则

- 所有改动为结构调整（移动/提取/重命名），业务逻辑零变更
- 向后兼容：`bridge_ws` 属性、`_send_pcm_to_bridge` 委托方法保证现有测试不改即过
- 每步独立提交，可单独回滚

## 遗留

- `gui/ops/__init__.py` 为空文件，未来可加 re-export 简化导入
- `speech/bridge.py` 的 `send_retry_backoff_s` 是实例属性（测试可覆盖），常量仍在模块级
