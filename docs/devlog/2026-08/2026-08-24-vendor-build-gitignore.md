# 2026-08-24 issue #851：.gitignore 吞掉 vendored npm 包源码，webgl 路径追踪用例 setup ERROR

## 背景与根因

`src/simulator/web/static/vendor/three-mesh-bvh/`（npm 包 three-mesh-bvh@0.9.14，
git 跟踪的 vendor 源码）自带 `src/core/build/` 源码目录，但 `.gitignore:14` 的
`build/` 规则（Distribution / packaging 段）误伤该目录——提交里从未有过这些文件，
fresh checkout 缺 `buildTree.js`/`geometryUtils.js` 等，`scene/index.js` 动态
import pathtrace 引擎（`scene/pathtrace/index.js`）时模块树断裂，Chromium 报
"Failed to fetch dynamically imported module"，`@webgl_gpu` 5 个路径追踪用例
setup ERROR。

## 变更功能点

- **修 .gitignore（issue #851）**：在 `build/` 规则后新增否定规则
  `!src/simulator/web/static/vendor/**/build/`，并附简体中文注释说明
  vendored npm 包的 build/ 是包自带源码、非构建产物，必须入库。
- **补 vendor 文件**：经 `npm pack three-mesh-bvh@0.9.14` 取官方 tarball，
  核对 package.json version 与 vendor 一致（0.9.14）后，仅把
  `package/src/core/build/` 整目录（8 个文件）拷入 vendor 对应路径；
  未覆盖/改动 vendor 任何已追踪文件。

## 验证

- 基线复现：`uv run pytest tests/simulator/render/webgl/test_pathtrace_renderer.py::test_pt_render_shape_and_dtype`
  复现 `TypeError: Failed to fetch dynamically imported module:
  http://127.0.0.1:59711/scene/pathtrace/index.js`（setup ERROR）。
- 修复后 `git check-ignore -v .../src/core/build/buildTree.js` 无输出（不再被忽略）；
  `git status --ignored --porcelain -- src/simulator/web/static/vendor/` 0 条
  `!!`（零爆炸半径，全仓 ignored 快照仅剩常规 `__pycache__`/`.venv`/`.pytest_cache`）。
- 新增文件：8 个，共 977 行（buildTree.js 152 / buildUtils.js 92 /
  computeBoundsUtils.js 68 / geometryUtils.js 159 / sortUtils.generated.js 70 /
  sortUtils.js 62 / sortUtils_indirect.generated.js 65 / splitUtils.js 309），
  index 统一 LF，与既有 vendor 文件一致。
- 目标测试：`uv run pytest tests/simulator/render/webgl/ -v` **21 passed**（含
  5 个路径追踪用例，含着色器编译预热 168.96s）。
- 全量：`uv run pytest tests/ -v` **1 failed, 2007 passed, 21 skipped**（235.53s）。
  唯一失败 `test_run_sim_panel_frame_uses_preview_resolution` 为 `httpx.ReadTimeout`
  （面板 frame.jpeg 首帧拉取超时）——该测试无 `xdist_group("webgl_gpu")` 标记，
  全量 16 worker 并行时与路径追踪重载用例抢独显导致首帧超时；单独重跑通过
  （10.74s）。故障模式（HTTP 读取超时）与本票修的模块加载断裂无关，属环境性
  GPU 争抢抖动，非本票回归，如实记录。

## 遗留问题

- 无。vendor 其余包（three-gpu-pathtracer 等）已自查无被忽略路径。
- `test_run_sim_panel_frame_uses_preview_resolution` 在全量并行下偶发
  httpx.ReadTimeout（无 webgl_gpu 组标记、抢 GPU 超时），单独跑稳定通过——
  若频繁复现可考虑将其并入 webgl_gpu 串行组，但超出本票文件面，未动。
