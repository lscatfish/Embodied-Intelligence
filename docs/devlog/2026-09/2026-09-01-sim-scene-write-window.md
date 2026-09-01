# 仿真面板场景写入独占窗口（issue #1098）

## 背景

全仓静态扫描票 #1098 指出：`MotionExecutor.busy` 只是 advisory 快照，面板三处端点
（`adjust_mount` / `reload_mount` / `load_layout`）的「查 busy → `await
yaw_animator.stop_and_wait()` → rematerialize/apply」在动画在途时（stop_and_wait 真实
让位 150~500ms）存在 TOCTOU 缝隙——窗口内 TCP 运动可获锁启动插值，场景重建落在
在途插值脚下（prev_pose 失效 → 碰撞钳制误判 → Agent 静默拿错误到位）。复查判定
真问题（ready-for-agent）。

## 修复（比 issue 建议多两点修正）

- **锁序修正**：不采纳「先令动画让位再获运动锁」（获锁挂起期间新动画又可启动，
  二次竞态）；改为**先占运动锁、锁内再令动画让位**（锁序 motion → anim 单向，
  全仓无反向嵌套路径，无死锁）。
- **消费者补全**：issue 漏列 `/api/randomize` 与 `/api/reset`（后者走
  `reset_to_default` → rematerialize，完全无运动让位，属 S15a 界定的「场景级
  重摆/重建写入端点」），一并换用统一窗口，不变量才真正闭合。

分层实现：

- `MotionExecutor.exclusive_window()`（motion 层原子让位语义，源上闭合）：持运动锁
  的 async context manager——窗口内新 `move_to` 排队不启动；busy 快照检查与获锁
  之间无调度点（asyncio.Lock 空闲时 acquire 同步完成），检查通过后不可能再撞入
  新运动。
- `PanelContext.scene_write_window()`（web 层编排，单一实现）：先占运动通道再打断
  在途动画；executor 未注入（测试装配）时退化为仅令动画让位。
- 五处消费者换用：`adjust_mount`（吸盘分支）、`reload_mount`、`load_layout`、
  `randomize`、`reset`。前三处保留 busy 409 快速失败（#469 UX 语义不变，409 是
  优化、正确性由持锁保证）；randomize/reset 无 409（裁判操作排队等运动完成，不再
  脚下改写）。
- 文档同步：`busy`/`rematerialize`/`exclusive_window` docstring、模块 docstring、
  `src/simulator/AGENTS.md` 三条目。

## 测试结果

- 新增：`test_motion_executor.py` 窗口直测两条（持锁挡新运动 / 排队等在途运动）、
  `test_panel_mount.py` 端点级竞态回归（动画在途调参 + 同窗口并发运动，AsyncClient
  同循环编排）、`test_panel_app.py` 运动中 reset 排队回归（修复前 reset 立即生效
  假红断言 `not reset_task.done()`）。
- `uv run pytest tests/simulator/ -m "not webgl_gpu and not optix_gpu"`：470 passed；
  ruff check/format 干净。
- 测试调试记录：reset 排队测试首版断言（stop 后验「仍在途中」）与排队的 reset
  存在锁唤醒顺序竞争，移到 stop 之前断言（生产行为无问题，纯断言时序）。

## 遗留

- 对象级写入端点（拖拽/扶正/工作台拖拽）维持「与运动并存」既有语义，不换窗口
  （S15a 界定，破坏面小）。
- `save_layout` 的 busy 409 是快照只读场景（保存瞬间略偏可接受），不动。
