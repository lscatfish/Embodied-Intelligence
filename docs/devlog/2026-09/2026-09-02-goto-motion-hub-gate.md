# issue #1062：waypoints/zones goto 接入 motion_hub 互斥闸

## 问题核实

`POST /api/waypoints/goto`（gui/api/agent.py）与 `POST /api/zones/goto`（gui/api/zones.py）
为 pre-hub 遗留端点：门禁仅 `gui.agent_running`（orchestrator 已注入即恒真），随后
`robot_move_to` 直落 `motion.manual().move_joint`，全链路无 `hub.require`。而任务运行期
orchestrator 会 `hub.activate("agent")`（agent/orchestrator.py `_start_task`），各标定
会话同理持 hub——期间操作员在标定页点「前往」或任意客户端直调，可在无任何报错的情况下
与任务/扫点编排物理交错（#667 期 4a 已拍板此类写端点须服务端兜底，这两端点是 4c 全仓
扫残留的漏网）。独立核实属实，非误报。

## 改动

- `gui/api/motion_control.py`：新增公开依赖工厂 `require_motion_module(hub, module_id="debug")`
  ——未激活/被他人占用 409，`detail={"active","message"}` 与统一端点/`/api/debug/arm/*`
  写端点同范式（单一实现，供两端点复用）。
- `gui/api/agent.py` / `gui/api/zones.py`：`/waypoints/goto` 与 `/zones/goto` 挂
  `Depends(require_motion_module(gui.motion_hub))`。模块语义取 `debug` 而非 `agent`：
  这两个 goto 的 UI 全部在 debug 语境页，且 `require("agent")` 恰会在任务运行中放行（语义反了）。
  `/zones/save`、`/waypoints/capture` 只读位姿，不设闸（位姿读取不属于运动动作）。
- 前端：新增 `frontend/src/utils/motionErrors.js::motionBusyMessage`（409 → `motionControl`
  locale 文案，active=null 用新键 `notActivatedHint` 引导先激活）；`ArmMovePanel.vue` goto
  catch 与 `CalibrationView.vue` 两个前往处理接入；zh/en locale 补键；dist 重建入库。
- `gui/AGENTS.md`：统一运动控制契约与点位契约两处同步 409 语义。
- 测试：`test_routes.py` 补 `/waypoints/goto` 行为用例（原先仅有路由存在性断言）与
  两端点「未激活 409 / hub=agent 409 / 激活后 200」六用例（HTTP 公开接口，先证伪后修复，
  修复前 4 个闸用例如期红）；既有 `test_goto_zone`/`test_goto_zone_not_found` 补
  `activate("debug")` 前置；payloads.py 补 `waypoint_goto` 工厂；前端 ArmMovePanel 测试补
  goto 409 本地化提示用例。

## 测试结果

- 后端：`uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` → 1786 passed, 17 skipped。
- Lint：`ruff format --check` 377 files already formatted；`ruff check` 全过。
- 前端：`npm test` 15 files / 81 tests 全过；`npm run build` 成功（dist 入库）。

## 遗留

- `goto_waypoint`（waypoints.get + move_joint）与 `/api/debug/arm/goto`
  （`ManualMotion.goto_named`）构成同一功能两处服务端实现——本票保守只加闸，
  去重另立票处理。
