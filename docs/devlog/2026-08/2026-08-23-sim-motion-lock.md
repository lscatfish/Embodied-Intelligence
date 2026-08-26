# 2026-08-23 仿真运动执行器锁语义接口化（issue #811，#685 长线终块，sim 侧）

## 背景

issue #811（#685 长线终块）：把 `busy` 语义的驱动从「测试白盒占用 `_motion_lock`」
收敛为「真实在途运动 + 公开接口（move_to/busy/stop）」——测试不再读写私有锁，锁的
互斥语义（#469/#485 模型）零变化。本票为 sim 侧流程，仅改两个测试文件，生产零改动。

## 修改文件

- `tests/simulator/test_panel_layouts.py`：`test_save_load_rejected_while_motion_busy`
  由白盒占用 `_motion_lock` 改为真实在途运动驱动（自建 time_scale=1.0 执行器与 app）
- `tests/simulator/test_panel_mount.py`：`test_adjust_and_reload_rejected_while_motion_busy`
  同手法改写；两文件头部 docstring 的「运动中拒调」表述同步为「真实在途运动
  move_to + busy + stop 驱动」

## 变更要点

两 busy 测试同构，各 3 处 `_motion_lock` 命中清零（含注释）：

1. **自建慢执行器 + app**：不再用默认 rig 的 time_scale=100，对齐
   `test_motion_executor.py:110` 手法自建 `time_scale=1.0` 的执行器与 app；
   VERY_SLOW 远目标（距 home ≈1.12m，自然时长 ~45s）持锁秒级，稳健不破 <5s 目标
2. **acquire → 真实持锁**：`asyncio.create_task(executor.move_to(远目标, "VERY_SLOW"))`
   + `await wait_until(lambda: executor.busy)`（共享 fixture，tests/conftest.py:87）
3. **release → 公开打断**：`executor.stop()` + `await asyncio.wait_for(move_task, timeout=5.0)`
   + `assert outcome.status == "stopped"`
4. **断言零变化**：`busy is True/False`、409 拒绝（layouts save/load、mount 调参/reload）、
   恢复 200 全部原样；`test_busy_property_readonly_and_safe` 不动

## 红线核查

- 生产零改动：`src/simulator/motion/motion_executor.py`、`src/simulator/web/app.py`
  均未触碰（app.py 的 `executor.busy` 消费 612/626/965/1014 仅只读确认）
- 锁互斥语义与 #469/#485 模型零变化
- 两文件 `_motion_lock` 命中归零（含注释）；全仓测试仅 test_motion_executor 直测执行器本体
- 明确不做（已登记 #811 评论）：`busy` vs `command_busy` 跨分支命名统一；#685 回写由主代理做

## 测试结果

- `uv run pytest tests/simulator/ -q` → 325 passed
- `uv run pytest tests/ -q` 全量 → **1995 passed, 16 skipped**（sim 分支全量无回归）
- `uv run ruff check src/ tests/` 通过；改动两文件 ruff format 干净
- 注：sim 分支存在 5 处与本次改动无关的存量格式漂移（mount.py/app.py/
  camera_ground_truth_testkit.py/test_panel_materials.py/test_robot_server.py），
  已还原不纳入本票

## 遗留 / 下一步

- #685 回写与 `busy`/`command_busy` 跨分支命名统一由主代理/后续票处理（#811 评论已登记）
