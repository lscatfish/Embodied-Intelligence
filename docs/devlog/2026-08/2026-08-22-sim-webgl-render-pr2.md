# 2026-08-22 仿真渲染 PR-2（光影模式）管线接线

分支 `feat/sim-lighting-pr2`（issue #752 / #747）。光照系统本体（`scene/lights.js`
预设表、`entities.js` 材质、阴影参数、`CapturePayload.lighting` 字段、
`WebGLRenderer.set_lighting`）由主会话提交（19c0666b 光照体验、fd6926db 设计文档）
完成；本 PR 只做**切换链路接线**，未动 lights.js 预设数值与 entities.js 材质参数。

## 修改文件

- `src/simulator/config/mount.py` — `_KNOWN_SECTIONS` 登记 `lighting` 节 +
  `load_lighting_preset()`（缺省/节缺失回 `default`；非字符串/空串抛
  SimulatorError；非空字符串放行——预设表唯一数据源在 JS 侧 lights.js，
  Python 不复制清单）
- `src/simulator/render/renderer.py` — `SceneRenderer` 抽象加 `lighting`
  property（默认 None）+ `set_lighting`（默认空操作），无光影能力实现自动继承
- `src/simulator/render/webgl/renderer.py` — `WebGLRenderer.lighting` 只读属性
  （返回 `_lighting`，供面板 API/视图载荷读取）
- `src/simulator/runner.py` — 两个 WebGLRenderer（CAPTURE + 面板预览）构造传
  `lighting=load_lighting_preset()`；`create_panel_app` 传入 `capture_renderer`
  （与 vision_server 同一实例，供光影切换同步两个渲染器）
- `src/simulator/web/app.py` — `create_panel_app(..., capture_renderer=None)` 新
  增可选参数；`GET/POST /api/render/lighting`；`_view()` 附加 `lighting` 字段
  （#457 scene_locked 先例）
- `src/simulator/web/static/panel_logic.js` — 光影纯逻辑：`LIGHTING_LABELS` /
  `lightingOptions` / `lightingRequest`（无外部依赖，node 可测）
- `src/simulator/web/static/index.html` — 光影模式下拉（选项 app.js 动态构建）
- `src/simulator/web/static/app.js` — 下拉构建（`Object.keys(LIGHTING_PRESETS)`
  唯一数据源）+ 轮询视图载荷 `lighting` 字段同步 `applyLighting` + 切换 change
  事件 POST
- 测试：`tests/simulator/render_testkit.py`（+`LightingRecordingRenderer` 替身）、
  `tests/simulator/test_panel_lighting.py`（新）、`tests/simulator/test_mount_config.py`
  （+load_lighting_preset 单测）、`tests/simulator/test_sim_cli.py`（+runner 接线断言）、
  `tests/simulator/render/webgl/test_webgl_renderer.py`（+lights_off 亮度语义）、
  `tests/simulator/panel_js/lighting.test.mjs`（新）、`tests/simulator/test_panel_app.py`
  （视图载荷契约同步 pop lighting）
- 文档：`src/simulator/AGENTS.md`、`src/simulator/web/README.md`（含对
  `docs/design/12-simulator-realistic-rendering.md` 的引用）

## 新增/变更功能点

1. **simulator.yaml `lighting:` 节**：键 `preset`（默认 `default`）。只作启动
   初值——**面板切换光影模式不写回 yaml**（无「面板修改写回 yaml」的既有通用
   路径，不新造写回机制；语义已写明于 mount.py / app.py docstring 与
   simulator/AGENTS.md）。
2. **API**：`GET /api/render/lighting` → `{"preset": 当前}`（来自渲染器实例属性）；
   `POST /api/render/lighting {preset}` → 对 CAPTURE + 面板预览两个渲染器同步
   `set_lighting`；非法 body（缺字段/非字符串）422、空串 400；未知预设 id 不在
   Python 校验（唯一数据源在 JS，出图时由 JS 抛 SimulatorError）。
3. **面板同步（#457 先例）**：视图载荷附加 `lighting` 字段，前端轮询后与本地
   当前预设比较、变化则 `applyLighting(scene.lights, preset)` 即时生效。
4. **面板 UI**：光照模式下拉（default 标准顶光 / dim 压暗 / lights_off 关灯），
   选项从 `Object.keys(LIGHTING_PRESETS)` 读（同源不硬编码第二份清单），label
   文案在 panel_logic.js；纯逻辑走 node 单测。
5. **DO_00 对齐调研**（见下）。

## 测试结果

- `uv run pytest tests/simulator/test_mount_config.py tests/simulator/test_panel_lighting.py tests/simulator/test_panel_app.py -q`：56 passed
- `uv run pytest tests/simulator/test_sim_cli.py -q`：9 passed（含 runner 接线断言）
- `uv run pytest tests/simulator/render/webgl/ tests/simulator/test_mount_config.py -q`：41 passed（真实 headless Edge 出图，含新增 `lights_off` 亮度语义测试——本机有 Edge/GPU 实测通过）
- `node --test "tests/simulator/panel_js/*.test.mjs"`：54 passed（含新增 lighting.test.mjs）
- `uv run ruff check src/simulator/ tests/simulator/`：全绿
- 全量 `uv run pytest tests/ -q`：见提交前最终确认

## DO_00 调研结论（遗留，本 PR 不动机械臂协议）

**现状**：`ToolHead.light_on` 是世界实体状态（`world/entities.py`），写入路径 =
`net/robot_server.py` 的 TCP `LIGHT_ON`/`LIGHT_OFF` 命令（真机机械臂控制器输出点）。
面板状态栏「灯光：开/关」读视图 `toolhead.light_on`（`app.py` 状态栏渲染）。**面板
无任何 API 写 light_on**；`POST /api/render/lighting` 只切渲染光影，不碰
`light_on`。

**打通成本评估**：把 `lights_off` 与 `light_on=false` 打通 = ① 新增一个写
`world.toolhead.light_on` 的面板端点（或经既有 TCP 协议通道）；② 决定语义（切
`lights_off` 是否自动把 `light_on` 置 false？`light_on` 只影响状态栏展示、不影响
渲染——渲染光影由 `lighting` 预设独立控制）。现状二者是正交的两个层面（一个世界
实体状态、一个渲染预设），打通无必须的渲染理由。

**结论与建议**：本 PR 不打通（渲染光影与协议灯光语义解耦，改协议属另一个 issue
范围）。设计文档 `docs/design/12-simulator-realistic-rendering.md` §3.4 已写明原则：
「真机 DO_00 是机械臂控制器输出点，仿真侧应对齐机械臂协议而非另造开关」——若后续
要打通，建议让 `LIGHT_ON/LIGHT_OFF` 协议命令在写 `light_on` 的同时联动切
`lights_off`/`default` 渲染预设（协议为源，渲染为果），由主会话裁决后另起票。

## 遗留问题 / 下一步

- 面板切换光影**不写回 yaml**：如需持久化需另起机制（现状语义 = yaml 只作启动初值）。
- DO_00 ↔ 渲染预设联动未打通（见上调研结论），等主会话裁决。
- 未知预设 id 的 Python 侧无校验：属预期（唯一数据源在 JS），若现场频繁误配可考虑
  未来把 LIGHTING_PRESETS 键列表下沉到 Python（PR-4 评估）。
