# 2026-08-23 移除程序自动灯光控制（issue #794）

## 变更功能点

灯光开关完全交由前端手动控制（ArmMovePanel `LIGHT_ON`/`LIGHT_OFF` 快捷按钮 → `POST /api/debug/arm/command`，及 `POST /api/debug/arm/light` 端点），程序一律不再自动操作灯光。删除以下 7 处自动调用（`RobotService.light` 服务方法与手动端点保留）：

1. `agent/tasks/scene_task.py` —— 任务一任务卡拍照前开灯、拍照后关灯
2. `agent/tasks/assembly_task.py` —— 任务二任务卡拍照前后开/关灯
3. `agent/tasks/assembly_step.py` —— `_locate_block`/`_locate_tray` 找块找槽的亮灯 try/finally（随灯光删除拆解为普通 with 块）
4. `agent/tasks/visual_search.py` —— `_find_block_at` 单站位找块亮灯一帧
5. `calibration/board/observation.py` —— `observe_board()` 全板观测亮灯/灭灯 try/finally
6. `calibration/compensation/session.py` —— 放置复检测量前亮灯、后灭灯
7. `robot/service.py` `reset()` —— 复位不再内联 `light_off()`，语义收敛为「释放 → 回原点」

## 测试

- `uv run pytest tests/ -q`：1980 passed, 16 skipped（环境在线性 skip，与本次改动无关）
- `uv run ruff check src/ tests/` 与 `ruff format --check`：全部通过
- 测试同步：`tests/embodied_agent/agent/test_centered_measurement.py` 中 `CenteringRobot` 的死留痕 `light_calls`（只记录、无断言）随调用点删除一并移除；无测试断言灯光命令序列，其余 fake 的 `light` 桩保留（`RobotService.light` 接口仍存在，供手动链路）

## 文档同步

- `docs/design/04-robot.md`：`reset()` 契约与「任务停止后恢复」条目去掉「关灯」
- `src/embodied_agent/calibration/AGENTS.md`：`observe_board()` 编排描述去掉亮灯/灭灯环节

## 遗留问题 / 备注

- 仿真侧 `LIGHT_ON`/`LIGHT_OFF` 联动光影预设的链路不动：手动按按钮仍切 `default`/`lights_off`；不再收到自动开关灯后，光影停留在启动对齐值。
- 拍照/检测不再自动补光，现场光照需由前端手动开灯保证。
