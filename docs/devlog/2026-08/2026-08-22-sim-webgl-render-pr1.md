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
- `src/simulator/runner.py`：CAPTURE 与面板预览渲染器切 WebGlRenderer（懒启动 + page_url 回调 + finally 关浏览器）
- `src/simulator/net/vision_server.py`：CAPTURE 渲染放 asyncio.to_thread（见「遗留问题/与计划冲突」）
- `src/simulator/web/static/app.js`：瘦身，3D 场景构建/摆位改 import scene/，交互/轮询保留
- `AGENTS.md` / `src/simulator/AGENTS.md` / `src/simulator/web/README.md` / `tests/AGENTS.md`：文档同步
- 测试改造：`test_panel_app.py` / `test_panel_arm.py` / `test_panel_mount.py` / `test_panel_layouts.py` / `test_panel_ux.py` / `test_vision_server.py` / `test_mount_config.py` / `test_sim_cli.py` / `test_e2e_assembly.py` / `test_renderer.py`

## 新增/变更功能点

- 渲染唯一实现 = WebGlRenderer（SceneRenderer 子类），经 headless Edge（playwright channel="msedge"，专属工作线程持有同步 API）向出图页要图。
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
