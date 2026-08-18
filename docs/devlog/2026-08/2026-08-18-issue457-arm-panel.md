# 2026-08-18 issue #457：仿真面板机械臂控制按钮 + 场景锁定键

## 背景

仿真 Web 面板（`src/simulator/web/`）此前只能看和拖（裁判操作），不能命令机械臂。
本票给面板加机械臂控制区（点动 + 直达 + 拖拽接缝预留）与场景锁定键。运动经 #481
的 `MotionExecutor`（runner 已注入 robot_server 同一实例，panel 也注入同一实例），
浏览器不模仿 TCP 协议；对外 TCP 协议零改动（test_robot_server 一行未动兜底）。

## 修改文件

- `src/simulator/web/app.py`：`create_panel_app(world, renderer, executor=None)`
  新增 executor 注入参数（缺省 None 时机械臂端点返 503）；`_view()` 助手统一返回
  面板视图载荷 + app 层附加会话态场景锁 `scene_locked`（world.panel_view 保持纯
  world 层，锁不放 world）；新增 REST 端点：
  - `POST /api/arm/jog`（axis/dir/step/gear）：点动，相对当前法兰走一步——平移 =
    当前位姿 + dir·step（mm→米）、旋转 = ROTATE_REL 同口径（RPY 增量 Z-Y-X 序
    叠加当前姿态，`rpy_to_quaternion`，step 度）；参数校验 400、越界 409。
  - `POST /api/arm/goto`（x/y/z 米 + rx/ry/rz 度）：目标位姿直达，固定 FAST 挡；
    越界 409。
  - `POST/GET /api/scene/lock`：场景锁（会话态内存，重启回默认不锁）。
  - 拖拽类端点（blocks/tray/cards/workbench move）加场景锁 409（总闸，先于
    workbench.locked 检查）；全部裁判/机械臂 POST 返回体统一切为 `_view()`。
- `src/simulator/runner.py`：`create_panel_app(world, renderer, executor=executor)`
  注入与 robot_server 同一个 `MotionExecutor` 实例。
- `src/simulator/web/static/panel_logic.js`：新增机械臂控制与场景锁纯逻辑——
  `GEARS`/`JOG_AXES`/`TRANS_STEP_PRESETS`/`ROT_STEP_PRESETS` 常量、
  `jogStepFor`（平移轴用平移步长、旋转轴用旋转步长）、`jogRequest`/`gotoRequest`
  （mm/° → 服务端 REST 载荷，goto 做 mm→米）、`canDrag`（场景锁 = 总闸，
  workbench.locked 只锁工作台）。
- `src/simulator/web/static/index.html`：新增「机械臂控制」区（挡位/平移步长/旋转
  步长选择 + 点动按钮盘容器 + 直达位姿表单与读取当前/执行按钮）+ 裁判模式新增
  「锁定场景」开关 + 场景锁观察窗叠加提示/禁拖样式。
- `src/simulator/web/static/app.js`：import 新纯逻辑；点动按钮盘按 `JOG_AXES`
  生成（每行 减/轴/加，一次点击走一步，POST /api/arm/jog）；直达表单（读取当前
  法兰位姿 mm/°、gotoRequest 组装 POST /api/arm/goto）；场景锁开关 POST
  /api/scene/lock；applyView 回写 sceneLockToggle + 观察窗 scene-locked 类 +
  状态栏场景锁；pickDraggable 改经 `canDrag` 判定（场景锁禁拖）。
- `tests_simulator/test_panel_arm.py`（新增）：pytest 端点测试——点动平移/旋转走
  一步位姿变化、默认 step/gear、参数校验 400、未注入执行器 503、直达 FAST 挡到位
  （spy move_to 记录挡位 + RX=180° → 朝下姿态）、越界 409、场景锁 409（拖拽类
  端点）、锁中臂可动、两级叠加、锁状态可读、锁是会话态内存（新 app 实例回默认）。
- `tests_simulator/panel_js/panel_arm.test.mjs`（新增）：node 单测——步长选择、
  点动/直达载荷组装、canDrag 三级态。
- `tests_simulator/test_panel_app.py`：`test_panel_view_endpoint_and_frontend_consumes_view`
  适配面板视图载荷新增 `scene_locked` 字段（pop 后与 world.panel_view() 逐字一致）。
- 文档：`src/simulator/AGENTS.md`（web/ 条目 + runner 条目 + 关键语义「面板机械臂
  控制与场景锁」+ 测试段）、`src/simulator/web/README.md`（机械臂控制与场景锁操作
  说明 + 目录说明 + node 测试段）。

## 新增/变更功能点

1. 机械臂控制三形态：点动（12 按钮 + 挡位/步长，一次点击走一步，相对当前法兰，
   旋转 ROTATE_REL 同口径）、目标位姿直达（XYZ mm + RX/RY/RZ °，固定 FAST 挡，
   `rpy_to_quaternion`）、拖拽接缝预留（本票只定义链路抽象，拖拽手势 UI 留后续票）。
2. 运动中再发命令经执行器串行锁排队（与 TCP 通道同语义）；运动中反馈由视图轮询
   （10Hz）法兰位姿实时变化承担。
3. 场景锁定键：会话态内存锁（重启回默认不锁）；锁定后拖拽类端点 409、机械臂端点
   不受限（锁场景不锁臂）；与 workbench.locked 两级叠加（场景锁 = 总闸）；锁经
   视图载荷 `scene_locked` 与 `GET /api/scene/lock` 双通道可读；前端 canDrag 禁拖
   + 观察窗置灰叠加提示。
4. 前端纯逻辑再抽层：机械臂控制与场景锁纯逻辑入 panel_logic.js，node 单测覆盖
   （#487 基建延续）。

## 测试结果

- `uv run pytest tests_simulator/test_panel_arm.py tests_simulator/test_panel_app.py -v`：
  30 passed（新增端点测试 + 受影响视图载荷适配）。
- `node --test "tests_simulator/panel_js/*.test.mjs"`：19 passed（12 既有 + 7 新增）。
- `uv run ruff check src/simulator/`：改动文件干净。
- 全量 `uv run pytest tests_simulator/ -v`：见下（本次会话跑通）。

## 遗留问题 / 下一步

- 真浏览器验证由用户手动执行：点动按钮走一步、挡位/步长切换、直达读取当前/执行、
  场景锁定键置灰禁拖且机械臂仍可控制（清单已写入 web/README.md）。
- 鼠标拖拽控制机械臂（拖拽会话 → 目标位姿 → executor.move_to 链路）留后续票，
  本票只定义接缝。
- #469（滑块实时调参）落地时与 #457 机械臂控制区协作。
