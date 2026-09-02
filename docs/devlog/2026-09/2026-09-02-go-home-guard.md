# 2026-09-02 issue #1027：HOME 未示教守卫 + 模板占位协议归零

## 背景与结论

issue #1027（标注"扫描存疑"）已独立核实为**真问题**。证据：

- `DEFAULT_WAYPOINTS` 中 HOME 行 = `_wp(y=-0.2, z=0.15, qw=1.0, note="原点")`
  （waypoint.py），是唯一非全零占位的内设点位；`pose_is_taught` 判据为四元数范数
  >= 0.5，HOME 模板范数恒 1 → **恒判"已示教"**，全仓未示教判定口径对 HOME 失效。
- `go_home` → `goto_waypoint(HOME)` 无未示教守卫（service.py）；`goto_waypoint`
  只挡点位不存在（KeyError），不挡未示教；`move_to` → `_check_z_lower` 只拦
  `z < z_lower_m`，HOME 模板 `z=0.15` 畅通放行。
- `docs/design/coordinate-system.md` 明示单位四元数 `(1,0,0,0)` = 法兰朝上、不是工作
  状态——模板里留的正是项目已在别处明令修正过的非工作姿态。
- `go_home` 触发面全部真实存在：任务一/二收尾 `return_home`、失败/异常
  `_recover_to_idle` → `_reset_after_agent_event`（该调用无异常包裹，恢复路径本身会
  失效）、语音/文字「复位/停止」、调试页手动 home、观察位缺失 fallback。
- ADR 0003 明确把「home 必须显式示教」的 precheck 列为遗留项（"留待后续"），
  本改动即补上该守卫。

**根因**：两个时代产物的叠加——HOME 模板坐标是首版占位值（当时其余点位全零），
占位协议（全零四元数 = 未示教）后来才建立，HOME 行是唯一违反该协议的行。

## 变更

1. **根因修复（waypoint.py）**：`DEFAULT_WAYPOINTS` 的 HOME 行改 `_wp(note="原点")`
   全零占位，与全仓占位协议统一。模板只在文件缺失时落盘，存量已示教现场配置零迁移。
2. **显式守卫（service.py `goto_waypoint`）**：点位未示教（`pose_is_taught` False，
   含 HOME 模板占位）抛 `ValueError(f"点位 {name} 未示教，请先在点位与校核页示教")`，
   不把占位坐标直发机械臂。守卫放在 goto_waypoint（复位/收尾/手动 goto 的共用入口，
   单点防护全覆盖），不放 `WaypointManager.get`（有大量只读消费方：标定会话、
   GUI、waypoint_pose）。`flows/base.py` 的 missing_fallback 捕 KeyError 语义不受影响。
3. **错误翻译（debug/arm_routes.py `/goto`）**：新增 `except ValueError → 400`
   （与同文件既有 ValueError→400 模式一致），未示教手动 goto 返回可读错误而非 500。
4. **测试**：
   - `test_robot_service.py`：新增 `test_untaught_waypoint_raises`（SCENE_OBS 全零占位
     抛 ValueError、movej 不下发）、`test_go_home_untaught_home_raises`（未示教 HOME
     go_home 抛错）、`test_go_home_taught_home_moves`（已示教 HOME 正常走 movej）；
     既有依赖"新鲜配置 HOME 已示教"的 3 个契约测试改为先示教 HOME（守卫生效后的
     正确前提）。
   - `test_arm_routes.py`：新增 `test_goto_untaught_waypoint_400`。
   - `test_agent_flow.py` / `test_speech_parallel.py` / e2e `linked_rig_testkit.py`：
     make_ctx / rig 补示教 HOME（编排复位/收尾经真实 RobotService 走守卫）。
5. **文档同步**：robot 模块 AGENTS.md、根 CONTEXT.md「原点/Home」词条、ADR 0003
   （关闭遗留项）、docs/design/04-robot.md 的 goto_waypoint 说明。

## 测试结果

- 证伪：新守卫测试在旧代码下 2 failed（goto_waypoint/go_home 对未示教点位不抛错）→
  修复后绿。
- 修复后引发的连锁失败（编排 make_ctx / e2e rig 未示教 HOME）已全部补齐示教。
- ruff format --check / ruff check（CI 等效范围）：全绿
- CI 等效门禁 `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：
  **1784 passed, 17 skipped**（全量；首轮曾有 vision/vm `test_capture_returns_new_image`
  单次超时失败，重跑稳定绿，判定为并行下时序脆弱与本次改动无关）

## 遗留 / 下一步

- GUI 手动 goto（`/waypoints/goto`、`/zones/goto`）走 `robot_move_to` → `move_joint`
  （move_to），不经 goto_waypoint，未覆盖本守卫——属人工显式操作且点位面板可见
  示教状态，暂不纳入本次最小改动；如需覆盖可将该端点改走 goto_waypoint。
- 存量现场若 waypoints.json 里 HOME 仍为旧模板值（qw=1.0 占位），守卫无法检出
  （范数 1 判已示教）——属"带病配置文件"，本改动不做迁移，与"存量已示教现场零迁移"
  一致。
