# 2026-07-31 架构深化审查与 ①-④ 落地

分支：`refactor/arch-deepening-candidates-1-4`（未推送）

## 背景
对 `src/` 各机制做架构深化审查（improve-codebase-architecture skill），产出 6 个深化候选。①-④ 经 grilling 确认可修复，本会话落地；⑤⑥ + HTML 报告发 Issue 留待后续。

## Issue
- #112 架构深化审查报告（含可渲染 HTML gist，6 候选总览）
- #110 ⑤ AgentContext 接缝一致化（Worth exploring）
- #111 ⑥ 连接代次守卫原语（Worth exploring）

## ①-④ 落地（每候选一个 commit）

### ④ `e8babc7` TcpLineClient._send_locked 模板
- net/tcp_line_client.py：基类沉淀 `_send_locked`（锁内惰性重连 + shield + 代次校验 + _do_transact/_parse_response），业务命令与探活共用。
- robot/client.py：`_send_command` 变薄；删 `_probe_transact` override、`_close_conn_if_current`、`_transact`；加 `_parse_response` 剥离行尾。
- vm_client.py：`send_raw` 变薄；删 `_transact` 透传。顺带为 VM 补 shield（修潜在 cancel-流错位）。

### ③ `b3e06fd` DetectBackend/EvidenceBackend 两层 Protocol
- vision/backend.py：新增 `EvidenceBackend` Protocol（detect_with_evidence/detect_pixels/find_candidates/color_profiles/runtime_readiness）；删"唯一接缝/对等"假声明。
- vision/service.py：`opencv_backend`（isinstance 具体类下转）→ `evidence_backend`（isinstance Protocol，返回 EvidenceBackend|None）。
- color_recognition_debug.py / gui/routes.py：调用方改用 `vision.evidence_backend`。
- tests/vision/test_color_calib_api.py：monkeypatch 适配。

### ② `bf5cdfd` CancellationGuard 深模块
- agent/context.py：新增 `CancellationGuard`（独占 flag + begin_task/end_task/request_cancel/checkpoint）；`cancel_flag` 公开可变字段 → `cancel: CancellationGuard`；`check_cancel` 委托。
- agent/orchestrator.py：4 处 cancel_flag 直写 → guard 调用；`_run_task` 统一 catch (TaskCancelledError, asyncio.CancelledError)。
- color_recognition_debug.py：删 CancelledError→TaskCancelledError 手动转换。
- 17 个 check_cancel 调用点不改（薄委托）。

### ① `e1aedfb` Web 可见性接缝
- robot/service.py：新增静默 `read_pose()`（无 @logged，供调试页轮询）。
- gui/log_visibility.py（新）：`VisibilityPolicy` 深模块——push_log 一处裁决 WS 下发（debug 隐藏 + info (module,action) 节流 2s + error/warning 直通）。
- gui/server.py：push_log 接入 VisibilityPolicy。
- debug/arm_routes.py：/debug/arm/pose 改用 read_pose。
- tests/gui/test_log_visibility.py（新）6 例；tests/debug/test_arm_routes.py 适配 read_pose。
- 根因：刷屏非探活机制本身，而是 ArmDebugPanel 250ms 轮询 get_pose（@logged info 业务方法）。

## 测试结果
- 全量 `uv run pytest tests/ -q` → 666 passed, 8 skipped（约 118s）。
- `uv run ruff check src/ tests/` → All checks passed。
- 每候选单独回归（agent/e2e/vision/net/gui/debug）均通过。

## 遗留 / 下一步
- 真机验证：④ shield 对 VM 取消流一致、② 取消双机制、① 调试页轮询不再刷屏，需上机确认。
- 设计文档：`docs/design/07-agent.md` 仍引用 `cancel_flag`（旧机制描述），待更新为 CancellationGuard。
- 分支未推送：`refactor/arch-deepening-candidates-1-4`，4 commits，待决定是否开 PR。
- ⑤⑥：#110/#111 留待后续评估。