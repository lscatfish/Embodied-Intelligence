# 2026-08-24 sim W3-2：app.js 控制器分区 + PanelState（#872）

## 变更

- `src/simulator/web/static/app.js` 收窄为启动装配（issue #872）：构建 scene → 建
  PanelState → 逐件 `init(state, deps)` → 启动两轮询间隔（VIEW_INTERVAL_MS=100 /
  FRAME_INTERVAL_MS=500 留 app.js）→ animate。交互逻辑按既有注释分区拆出。
- 新建 `src/simulator/web/static/panel_state.js`：`createPanelState()` 产出共享状态容器
  （latestView / currentLighting / currentWristLight / currentMaterials），各控制器读写
  同一实例；拖拽冻结/epoch、点选、调参状态留在各自控制器模块内。
- 新建 `src/simulator/web/static/controllers/` 七个控制器件，每件 `export function
  init(state, deps)`（deps 传 scene 与跨控制器回调，不新增全局变量）：
  - `observers.js`：轮询（pollView/refreshCameraFrame）+ 视图→面板 UI 更新（applyView
    含环境光档/腕部光/材质同步 + 状态栏 + 场景锁回写 + 泵音播停 + gripBtn 变色）+
    共享基础设施（postJson/postView/flangeRpyDeg/下拉构建与同步）。
  - `drag_select.js`：裁判拖拽（pointer 三事件 + 冻结/epoch）+ 点选 + 选择面板 +
    随机/重置/任务卡上传 + 工作台/场景锁 toggle。
  - `arm_panel.js`：机械臂点动按钮盘 + 直达 + 读位姿。
  - `mount_panel.js`：工具头安装参数滑块/数值调参 + 保存/重置。
  - `render_controls.js`：灯光/材质下拉 change handler + 镜头畸变调参区。
  - `panel_actions.js`：吸盘 grip/release + 扶正 + yaw 步进 + 面板消息。
  - `layout_panel.js`：布局存档列表/保存/载入/删除。
- 跨控制器共享（observers 导出，禁止复制实现）：`applyView`（postView/轮询/mount/卡片
  上传复用）、`postJson`/`postView`（各控制器都要用）、`pollView`（拖拽/面板动作/布局
  载入复用；拖拽冻结/epoch 判定状态留 drag_select，经 deps 注入的 `getDragPollState`
  读取）、`flangeRpyDeg`（applyView 与 readPoseBtn 共用）。
- 行为红线核对：API 路径、元素 id、字符串字面量、模板字面量、常量（CLICK_SLOP_PX=5、
  10Hz/2Hz）与重构前逐字一致（脚本对比 + 逐块人工复核）。

## 测试结果

- `node --check` 全部 9 个 js 文件语法通过。
- `node --test "tests/simulator/panel_js/*.test.mjs"`：85/85 通过（panel_logic 未动）。
- `uv run pytest tests/simulator/ -v`：346 通过 / 1 失败。
  - 失败：`test_panel_app.py::test_panel_view_endpoint_and_frontend_consumes_view`
    —— 该测试读 `static/app.js` 源码断言旧单文件结构（`"/api/panel/view"`、
    `from "./scene/card_texture.js"`、`from "./panel_logic.js"` 出现在 app.js 文本），
    本票按 #872 把 `/api/panel/view` 拉取与 scene/panel_logic import 迁至
    `controllers/`，app.js 文本自然不再含这些串。属「锁旧实现内部细节」的结构性断言，
    需随 #872 迁移；因本票白名单「禁止 tests/**」未改测试（详见交付报告偏离清单）。
- `uv run ruff check src/ tests/` 通过；`ruff format --check` 无漂移。

## 遗留 / 下一步

- `test_panel_view_endpoint_and_frontend_consumes_view` 的结构性断言需迁移到新结构
  （改读 `controllers/observers.js` 与 `controllers/drag_select.js` 等），由主会话
  按白名单决策后处理。
- 真浏览器人工验证清单（合入门槛，主会话执行）见交付报告，CI 不替代。
