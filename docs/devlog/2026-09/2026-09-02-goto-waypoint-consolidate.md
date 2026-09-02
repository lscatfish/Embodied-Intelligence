# issue #1293：收编 goto_waypoint 双实现，waypoints/zones goto 收敛到 ManualMotion.goto_named

## 问题核实

「移动到命名点位」服务端两处实现并存（#1062 复查「附带观察 ④4」落档）：

- `POST /api/waypoints/goto`（gui/api/agent.py）：`gui.waypoints.get(name)` + `gui.robot_move_to(pose)`
  直发 `motion.manual().move_joint`——无未示教守卫、动作挡位用 `MANUAL_ABSOLUTE_JOINT`（默认 contact）；
- `POST /api/debug/arm/goto`（debug/arm_routes.py）：`ManualMotion.goto_named` →
  `robot.service.goto_waypoint`——查表 + #1027 未示教守卫 + 挡位 `MANUAL_NAMED_WAYPOINT`（默认 transit）。

同一功能双实现，且 waypoints/goto 这条线漏了 #1027 守卫（全零占位会直发机械臂到 Lua 才 IK 报错）。
另外 `/api/zones/goto`（gui/api/zones.py）与 waypoints/goto 同根（共用 `robot_move_to`、同样无守卫）。
独立核实属实，非误报。

## 改动

- `gui/server.py`：新增 facade `robot_goto_waypoint(name)`（→ `ManualMotion.goto_named`），
  删除原 `robot_move_to`（收敛后无调用点）。
- `gui/api/agent.py` `/waypoints/goto` 与 `gui/api/zones.py` `/zones/goto`：主体改为
  `gui.robot_goto_waypoint`，KeyError→404（保留原「点位不存在」口径）、ValueError→400（#1027 守卫语义）；
  409 互斥闸与 503 未启动守卫不变。`/api/debug/arm/goto` 本就走 `goto_named`，不动。
- 行为变化（评审把关）：动作挡位从 `MANUAL_ABSOLUTE_JOINT`（contact）→ `MANUAL_NAMED_WAYPOINT`（transit）；
  未示教点位从「直发占位坐标 → Lua IK 报错」变为 400 明确提示。已示教点位前后行为一致。
- 前端：`api.js` 路径与响应字段不变，无需改动（400/404 的 detail 经 `request()` 转 `Error.message` 可读展示）。
- `gui/AGENTS.md`：点位契约补收敛说明（404/400 语义）。
- 测试：`test_routes.py` `TestWaypointGoto` 与 zones goto 用例 mock 从 `move_joint` 换 `goto_named`
  并锁参数，补「未示教 → 400」各一用例；`test_arm_routes.py`/`test_robot_service.py` 不动（守卫在服务层已锁）。

## 测试结果

- `uv run pytest tests/embodied_agent/gui/test_routes.py` → 67 passed。
- `uv run pytest tests/embodied_agent/debug/test_arm_routes.py tests/embodied_agent/agent/test_robot_service.py` → 124 passed。
- Lint：`ruff format` / `ruff check` 全过（全量见 CI 等效流程）。

## 遗留

- 无。zones/goto 已一并收敛，`robot_move_to` 删除，`goto` 语义全仓唯一实现收敛到
  `ManualMotion.goto_named`（`robot.service.goto_waypoint`）。
