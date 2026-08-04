# 2026-08-05 删除任务二识别调试功能（issue #240）

## 本次修改了哪些文件

- 删除前端页面与入口：`ColorRecognitionView.vue`、`SelectionEvidencePanel.vue`（调试证据面板，删除后无引用方）、`/color-recognition` 路由、顶部导航链接、`api.js` 中 4 个调试接口封装、`StatusBar.vue` 调试状态徽标、`locales/zh.json` / `en.json` 对应文案键。
- 删除后端调试链路：`agent/tasks/color_recognition_debug.py`（会话/任务对象与异常）、`orchestrator.py` 的调试会话方法/守卫/停止分支、`agent/state.py` 的 `EXECUTING_DEBUG`、`gui/server.py` 与 `gui/api/agent.py` 的 4 个 `/api/color-recognition/*` 接口。
- 删除运动调试流程：`motion/flows/color_debug.py`、`MotionManager.start_color_debug()`、`motion/configuration.py` 中 9 个 `color_debug.*` 动作目录条目（45 → 36 项，七类 → 六类 flow）。
- 删除视觉调试接口：`VisionService.runtime_readiness` 与 `OpenCVDetectBackend.runtime_readiness`。
- 运动配置仓库新增旧文件一次性迁移：加载时丢弃目录外旧键、以默认值补齐缺失键并重写，迁移后仍严格校验。
- 删除配套测试：e2e 调试冒烟、GUI 调试接口契约、编排器调试会话用例、视觉就绪检查用例；更新运动配置目录统计、路由契约（含"调试接口不再注册"断言）与新增迁移测试。
- 同步文档：`docs/design/01-config.md`、`03-vision.md`、`04-robot.md`、`07-agent.md`、`08-gui.md`，`agent/AGENTS.md`、`gui/AGENTS.md`、`vision/AGENTS.md`、`tests/AGENTS.md`。

## 新增/变更的功能点

- 前端不再出现"任务二识别调试"导航、页面与状态徽标；旧地址不再进入调试页。
- 后端不再注册 `/api/color-recognition/*` 接口，编排器不再持有调试会话状态与专用执行状态。
- "运动配置"页面从七类 45 项收敛为六类 36 项动作。
- 正式任务二共用的单步装配执行器（`AssemblyStepExecutor`）与其他六类流程、动作保持不变；本地已调好的 36 项运动档案原值保留。
- 旧现场 `runtime_config/motion/assignments.json`（含 `color_debug.*` 键）首次加载自动迁移，不再校验失败。

## 测试结果

- `tests/agent/test_motion_configuration.py`：6 passed（含新增旧文件迁移用例）。
- `tests/gui/test_route_contract.py`：2 passed（含"调试接口已删除返回 404"断言）。
- 受影响的 agent/gui/vision/motion 测试文件：41 passed。
- 全量：968 passed、8 skipped；`tests/speech/test_pc_service_http.py::test_health_not_ready` 为改动前既有的本机环境性失败（已在未改动分支复现），`tests/ai/test_ai_retry.py` 单测通过（全量中偶发网络型 flaky）。
- `uv run ruff check src/ tests/`：通过。
- 前端 `npm run build`：通过（dist 未入库，无需提交构建产物）。

## 遗留问题或下一步计划

- 待现场验证：旧运动档案文件迁移后其余 36 项档案值与保存流程正常。
- 按约定将本次变更委派 git-committer 子代理逻辑分组提交，并创建 PR 关联 issue #240。

## Review 修复（2026-08-05）

PR #244（关联 issue #240）经 review 后做了如下修复，未改动上方既有删除范围。

### 本次修改了哪些文件

- `src/embodied_agent/motion/configuration.py`：`_migrate_if_needed` 迁移逻辑调整（见下方功能点）。
- `tests/agent/test_motion_configuration.py`：新增 2 个回归用例。
- 根 `AGENTS.md`：代码分层表 `motion/configuration.py` 行由「45 项运动动作目录、七类 flow」同步为「36 项运动动作目录、六类 flow」。
- 本 devlog：`docs/devlog/2026-08/2026-08-05-issue240-remove-color-recognition-debug.md`。

### 新增/变更的功能点

- 迁移先校验后落盘：`_migrate_if_needed` 在迁移落盘前先调用 `self._validate_assignments(migrated)` 校验档位值合法性；非法档案不迁移、不落盘，直接交上层校验报错，现场文件保持不变。
- 陈旧 confirmations 过滤：迁移时过滤指向目录外动作的陈旧 confirmations，迁移后落盘文件不再残留指向已删 `color_debug.*` 动作的死条目。

### 测试结果

- `tests/agent/test_motion_configuration.py`：8 passed（6 原有用例 + 2 新增回归用例）。
- `uv run pytest tests/agent/ tests/gui/test_route_contract.py tests/gui/test_motion_configuration_routes.py`：311 passed。
- `uv run ruff check`：通过。
