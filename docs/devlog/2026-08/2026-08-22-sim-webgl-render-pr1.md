# 2026-08-22 仿真渲染 WebGL 统一 PR-1：核心切换

> 对应 issue #752（实施：仿真渲染 WebGL 统一与真实光影，技术方案与分期）的 PR-1。
> 分支 `feat/sim-webgl-render`（基于 sim），worktree 隔离开发。

## 修改文件

### 新增
- `src/simulator/render/webgl/`（`__init__.py` / `renderer.py` / `browser.py` / `protocol.py`）——WebGL 出图子包
- `src/simulator/web/static/scene/`（`index.js` / `entities.js` / `card_texture.js` / `camera_math.js`）——面板与出图共用场景模块
- `src/simulator/web/static/capture.html` / `capture.js`——出图页
- `tests/simulator/render/webgl/`（`test_protocol.py` / `test_webgl_renderer.py` / `test_vision_webgl.py` / `conftest.py`）——WebGL 语义测试
- `tests/simulator/render_testkit.py`——FakeJpegRenderer / webgl_available / start_panel_server
- `tests/simulator/panel_js/scene_math.test.mjs`——camera_math 纯逻辑 node 单测
- `docs/devlog/2026-08/2026-08-22-sim-webgl-render-pr1.md`（本文）

### 修改
- `pyproject.toml`：新增 extra `webgl = ["playwright>=1.40.0"]`（注：PyPI 无 "playwright-core"，那是 npm 包名，Python 侧对应 playwright）
- `src/simulator/render/renderer.py`：删 PinholeRenderer 及其全部辅助，留 SceneRenderer 抽象 + capture_filename（六色 BGR 常量迁移 JS）
- `src/simulator/render/__init__.py`：公开面改为 SceneRenderer / capture_filename
- `src/simulator/runner.py`：CAPTURE 与面板预览渲染器切 WebGLRenderer（懒启动 + page_url 回调 + finally 关浏览器）
- `src/simulator/net/vision_server.py`：CAPTURE 渲染放 asyncio.to_thread（见「遗留问题/与计划冲突」）
- `src/simulator/web/static/app.js`：瘦身，3D 场景构建/摆位改 import scene/，交互/轮询保留
- `AGENTS.md` / `src/simulator/AGENTS.md` / `src/simulator/web/README.md` / `tests/AGENTS.md`：文档同步
- 测试改造：`test_panel_app.py` / `test_panel_arm.py` / `test_panel_mount.py` / `test_panel_layouts.py` / `test_panel_ux.py` / `test_vision_server.py` / `test_mount_config.py` / `test_sim_cli.py` / `test_e2e_assembly.py` / `test_renderer.py`

## 新增/变更功能点

- 渲染唯一实现 = WebGLRenderer（SceneRenderer 子类），经 headless Edge（playwright channel="msedge"，专属工作线程持有同步 API）向出图页要图。
- `CapturePayload`（protocol.py）为 Python↔JS 出图契约单一来源；`view_matrix_from_camera_view` 在 Python 组装 4×4 列主序 view matrix（含相机绕 x_cam 翻转 π 对齐 three 视线与像素 v 方向）。
- 出图页 capture.html/capture.js：window.__ready / __capture(payload)→base64；相机矩阵由 payload 直设（JS 不含内参推导）；near/far 取 camera_math.js 常量。
- scene/ 模块：createScene / applyView / renderCapture；出图页 baseGroup 保持 identity（three 世界 = 基系），面板页 rotation.x=-π/2（观察视角）；相机位姿挂 camRig Group（matrixWorldAutoUpdate=false 防 three 覆盖）。
- 投影/视图矩阵对齐 camera.py（六色顶面色域命中、检测全链路解算基坐标通过）。
- CAPTURE 同步一问一答语义、capture_filename 命名、落盘上限不变；面板 frame.jpeg 仍 to_thread。
- 六色 RGB 单一颜色源收敛到 scene/entities.js（面板与出图共用）。

## 测试结果

- `tests/simulator/render/webgl/` 11 个全过（协议数学 + 真实 WebGL 语义 + vision 链路回归）
- `tests/simulator/test_e2e_assembly.py` 2 个全过（六块进槽 + 任务卡出图，真实 WebGL 渲染）
- `uv run ruff check src/ tests/` 全绿；`ruff format` 收口
- node 单测 `node --test "tests/simulator/panel_js/*.test.mjs"`：48 pass / 1 fail（scene_math 一个越界点断言已修）

## 遗留问题 / 下一步

1. **与 #752「net/vision_server.py 零改动」冲突（已最小修正）**：WebGL render_jpeg 阻塞等待浏览器且出图页刷新任务卡贴图需访问面板 API；若 CAPTURE 在事件循环线程直接调用，事件循环被阻塞 → 面板无法响应浏览器 → 整帧超时。已把 `_capture` 渲染改为 `asyncio.to_thread`（协议/回执语义零变化）。这与 #752 字面「零改动」冲突，但属必要修正。
2. **浏览器启动需访问面板**：page_url 必须返回出图页完整 URL（含 /capture.html）；goto 到面板根会加载 index.html（不置 __ready）导致启动超时。已在 HeadlessBrowser docstring 与 runner 注明。
3. 全量 `uv run pytest tests/ -v` 尚未跑（因涉及浏览器/GPU 的测试较多，本地已分别验证 webgl 与 e2e 块；全量回归待主会话评审前补跑）。
4. 面板观感/人眼验证由主会话（有视觉）接手；渲染图路径：webgl 测试临时产物 `/tmp/webgl_render_full.png` 与 `/tmp/webgl_render_small.png`。
5. 文档同步已做（根/simulator/web/tests AGENTS.md）；PR 待主会话评审后开（原计划变更）。

## 评审修复（同日，主会话双轴 code-review 处置）

### 修改文件

- `src/simulator/render/__init__.py` / `src/simulator/render/webgl/__init__.py`：删除 re-export 门面（上文「修改文件」中「公开面改为 SceneRenderer / capture_filename」的处置已推翻），恢复纯 docstring 包声明——issue #530 已消除门面，符号一律走定义模块全路径（两门面零消费方）。
- `src/simulator/web/static/capture.js`：删调试钩子 `window.__scene`（出图页只暴露 `__ready`/`__capture`，spec 约束）。
- `src/simulator/render/webgl/browser.py`：`HeadlessBrowser.start()` 的「检查-启动-等就绪」临界区加 `threading.Lock`（`_start_lock`）——render 走 `asyncio.to_thread` 后 CAPTURE 与 frame.jpeg 可能在两个线程池线程并发首次触发懒启动，无锁 bool 检查会拉起两个浏览器/状态错乱；持锁等就绪（start 返回 = 出图页就绪，契约不变），不引入异步锁（线程域非协程域）。
- `src/simulator/render/renderer.py`：`SceneRenderer` 增默认 `close()`（空操作）——渲染器生命周期约定（持有外部资源的实现覆盖；阻塞式清理须包 `asyncio.to_thread`），注入替身类型完整。
- `src/simulator/runner.py`：`run_sim` 加可选关键字参数 `capture_renderer` / `panel_renderer`（缺省构造 WebGLRenderer，生产路径不变；对外签名只增不改）——渲染器注入缝，测试注入替身后纯逻辑测试不再被浏览器环境门控；finally 清理链两处 `renderer.close()`（内含线程 join 最长 10s）改 `await asyncio.to_thread(...)`（禁事件循环阻塞）。
- `tests/simulator/test_sim_cli.py`：4 条 runner 集成测试（三件套起停清理 + 3 条布局恢复）经 `_run_sim_with_fake_renderers` 注入 FakeJpegRenderer，移除 `skipif(webgl_available())`——CI 无浏览器环境也覆盖 runner 编排/清理链与布局恢复纯逻辑（真 WebGL 出图语义仍由 `tests/simulator/render/webgl/` 的 skipif 测试锁定）。
- `tests/simulator/test_panel_app.py`：`test_panel_view_endpoint_and_frontend_consumes_view` 的 scene 源断言改为读 `scene/index.js` + `scene/entities.js` 拼接——工具头方向约定注释「局部 +Z = 基系下方」（issue #456 回归防护）随工具头**几何构建**留在 entities.js（迁移时原样保留、未丢失），而摆位断言（addScaledVector/cameraBox）在 index.js，两文件拼接后全部断言成立（注释语义零损失，不重复两处）。
- 全仓 `WebGlRenderer` → `WebGLRenderer` 机械替换（对齐全仓 `webgl` 路径与文档「WebGL」大写惯例，three.js 自家命名同款；import 路径不变）——src/tests/docs 含 devlog 全部提及处。
- 文档同步：`src/simulator/AGENTS.md`（renderer.py close 约定 / webgl 子包懒启动锁与全路径导入 / runner 注入缝与清理 to_thread / 测试段）、`tests/AGENTS.md`（skipif 登记段补 runner 集成测试不再门控）。

### 明确不修（评审已接受）

vision_server 的 `asyncio.to_thread` 偏离（必要，协议零变化）、playwright 包名、page_url 含 capture.html、view_matrix 绕 x_cam 翻转 π（数学已验证）、camRig Group 承载、`browser.py` 的 `queue.Queue` 无泛型等风格项。

### 测试结果（评审修复后回归）

- 全量 `uv run pytest tests/ -q`：**1909 passed / 21 skipped**（skip 均为既有登记的环境在线性，非本次引入；test_sim_cli 4 条 runner 集成已不再 skip）
- WebGL 真出图块（render/webgl/ + test_e2e_assembly + test_mount_config）：32 passed / 0 skipped（本机 Edge + GPU 实跑，含真 WebGLRenderer 的 run_sim 预览分辨率接线）
- `uv run ruff check src/ tests/` 与 `uv run ruff format --check src/ tests/` 全绿
- node 单测 `node --test tests/simulator/panel_js/*.test.mjs`：49 pass / 0 fail

### 遗留

PR 由主会话复审后统一开。
