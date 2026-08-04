# 2026-08-05 机械臂调试独占锁收敛到写端点（修复只读轮询 409）

机械臂调试面板（ArmMovePanel）显示"未连接"但顶部状态条显示"机器人已连接"；通过面板操作时频繁报
`Error: 机械臂正被 debug:xxx 占用`。根因：`/arm` router 级挂了 `_exclusive_robot_operation` 机械臂独占锁，
前端 250ms 用 `Promise.all` 并行轮询 `GET /pose` + `GET /status` 时互相撞锁返回 409，`poll()` 的 catch
把连接状态误置为 false；且轮询请求短暂持有锁，导致用户 jog 撞上锁窗口误报"被 debug:xxx 占用"。

## 本次修改了哪些文件

- `src/embodied_agent/debug/arm_routes.py`：独占锁 `_exclusive_robot_operation` 从 router 级依赖改为只挂在会下发运动/硬件命令的写端点（`POST /jog`、`/goto`、`/save`、`/home`、`/grip`、`/release`、`/light`、`/goto_pose`、`/command`）；只读/纯配置端点（`GET /pose`、`GET /status`、`GET/POST /limits`）不再占用锁；更新 `create_arm_router` 函数注释说明锁覆盖范围。
- `tests/debug/test_arm_routes.py`：`_make_client` 增加可选 `gate` 参数；新增 `TestArmLockScope` 测试类共 5 个用例（真实 `RobotOperationGate` 被外部流程占用时，只读端点 `/status`、`/pose`、`/limits` 仍返回 200；写端点 `POST /jog` 返回 409 且 detail 含"被 xxx 占用"；gate 空闲时 `POST /jog` 返回 200）。

## 新增/变更的功能点

- 前端 250ms 并行轮询 pose+status 不再互相 409，面板状态灯与顶部状态条信号源一致（均为 `is_connected`）。
- 轮询不再占用独占锁，用户 jog 等操作不再误报"被 debug:xxx 占用"。
- 会下发运动/硬件命令的写端点仍与 Agent 任务、标定等流程互斥：Agent 运行任务期间手动操作面板仍返回 409，属预期安全行为。

## 测试结果

- `uv run pytest tests/debug/test_arm_routes.py -q`：56 passed（51 个既有用例 + 5 个新增锁作用域用例）。
- 关联回归 `uv run pytest tests/agent/test_robot_operation_gate.py tests/gui/ -q`：164 passed。
- 前端无需改动（后端修复后 409 消失，`api.js` 与组件未变）。

## 遗留问题或下一步计划

- 待现场/真机验证：面板状态灯与顶部一致、jog 不再误报；Agent 运行中手动操作面板仍提示"被占用"（预期互斥）。
- 本次未改前端；若后续需区分"Agent 未启动(503)"与"机械臂掉线"的状态展示，可再细化 `ArmMovePanel.vue` 的 poll 错误处理。
