# 2026-08-18 issue #508 吸盘泵开关模型

分支：`feat/508-sim-pump-switch`（基于 sim，PR 回 sim）。Issue：#508。

## 修改文件

- `src/simulator/entities.py`：`ToolHead` 新增 `pump_on: bool = False`（泵开关状态，GRIP/RELEASE 写）
- `src/simulator/spring.py`：退役 `SUCTION_MIN_SEAL_COMPRESSION` 常量、`SuctionSpring.min_seal_compression` 字段与 `is_sealed()`；模块 docstring 参数映射表删除 min_seal 行并注明新判定口径
- `src/simulator/errors.py`：删除 `EmptyGripperError`/`GripperBusyError`（无剩余抛出点）
- `src/simulator/__init__.py`：清理上述异常类与 `SUCTION_MIN_SEAL_COMPRESSION` 的导出
- `src/simulator/world.py`：`grip`/`release` 重写为泵开关（grip=开泵+立即评估并返回当前持有、release=关泵）；新增私有 `_evaluate_suction()`（判定+吸附唯一实现：引擎接触 + 投影圆包含）；`step()` 内接持续判定；`_suction_lock`（threading.Lock）簿记互斥；`reset_to_default`/`randomize_layout` 的泵态/持有写路径收进 `_suction_lock`；`_toolhead_dict(internal)` 参数化，`pump_on` 只进 `panel_view`
- `src/simulator/physics/ticker.py`：`PhysicsTicker.__init__` 新增 `on_step` 钩子（每步进周期后回调，供世界层挂持续语义）；`_run` 内 on_step 回调异常捕获 + logging 记录（含 Hz）后继续 tick（后台线程静默死亡比记录后继续更不可接受）
- `src/simulator/robot_server.py`：`_grip`/`_release` 删异常捕获恒回 OK（GRIP=开泵、RELEASE=关泵），docstring 幂等语义更新
- `src/simulator/web/app.py`：`panel_grip`/`panel_release` 返回 `{ok: true, holding, pump_on}`（ok 恒 True），删异常捕获与 ok:false 分支
- `src/simulator/web/static/`（index.html/app.js/panel_logic.js）：吸取按钮随泵态变绿（`.pump-on`）；状态栏加「泵: 开/关」；泵工作音改为 `pump_on` 真源（`shouldRunSuctionPump(pumpOn)`）；失效注释更新（工作音真源 / grip 恒 ok）
- 测试：`tests_simulator/test_world_model.py`、`test_panel_ux.py`、`test_robot_server.py`、`panel_js/panel_ux.test.mjs`
- 文档：`src/simulator/AGENTS.md`（文件地图 + 「泵开关与吸附判定」关键语义）、`src/simulator/README.md`、`docs/adr/0019-simulator-3d-physics-mujoco.md`（第 54 行 min_seal 表述处增补退役注记，不改写原文）

## 新增/变更功能点

1. GRIP（TCP 与面板同源）= 开泵、RELEASE = 关泵；泵开期间在物理步进收敛点（`SimWorld.step`，后台 ticker 与运动沉降均经过）持续判定吸附
2. 吸附判定两条件：① 引擎接触（`physics.contacts()` 吸盘体 ↔ 方块体接触对）；② 投影圆包含（吸嘴尖投影圆完全落入方块顶面，含 yaw）。判定+吸附收敛 `_evaluate_suction` 一处
3. 压缩量密封门槛（0.01m）退役，压缩量读数保留供展示/渲染
4. 全部幂等无异常：已持有再开泵、空泵关泵均不报错（异常类连定义带引用删除）
5. `reset`/`randomize` 后泵回关闭（干净状态 / 整体重摆 = 泵关；写路径收进 `_suction_lock` 与 ticker 线程互斥）
6. 对外 `snapshot()` 字段集冻结（红线）；`pump_on` 只进 `panel_view` 内部通道
7. 并发保护：`_suction_lock`（threading.Lock）串行化后台 ticker 与 asyncio 线程的泵/持有簿记读-改-写（grip/release/randomize/reset 全部写路径收敛），引擎操作仍由 PhysicsWorld 内部锁保护；锁序恒 _suction_lock → physics_lock，无死锁
8. `grip()` 返回 `self.toolhead.holding`（当前持有契约）：已持有再开泵返回同一方块（面板 holding 恒为当前持有色）
9. ticker `on_step` 回调异常：捕获 + logging 记录（含 Hz）后继续 tick，后台线程不静默死亡

## 评审修复（第二轮，.scratch/reviews/ 两轴评审打回后）

- Spec F1：新增 `test_release_under_pressure_does_not_slide`（关泵受压不滑走防回归用例）
- Spec F2：`grip()` 返回改回 `self.toolhead.holding`；world/panel 幂等测试断言第二次返回同一方块
- Standards F1：`randomize_layout`/`reset_to_default` 泵态/持有写路径纳入 `_suction_lock`
- Standards F2：ticker `on_step` 异常捕获 + logger 记录 + 继续 tick（docstring 说明取舍）
- Standards F3：app.js 两处失效注释更新（工作音真源 pump_on、grip 恒 ok）
- Standards F4：ADR 0019 min_seal 表述处增补退役注记（不改写原文）
- 观察级条目（泵音真源 / _suction_lock 新增 / panel_grip 窄竞态）按裁决不处理

## 测试结果

- `uv run pytest tests_simulator/ -q`：基线 208 → 最终 213 全绿（删密封边界 1 个、新增泵开关/面板泵态/防滑 6 个；e2e 装配闭环不改一行保持通过）
- `node --test tests_simulator/panel_js/`：37 全绿（泵音判定改为泵态真源）
- `ruff check/format src/simulator tests_simulator`：通过

## 遗留问题或下一步

- 无遗留代码问题。面板按钮变色/泵音听感为浏览器人工验证项（headless 无法覆盖），真机接入后按需人工冒烟。
