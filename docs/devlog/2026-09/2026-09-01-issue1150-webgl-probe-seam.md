# 2026-09-01 #1150 webgl_available 探测注入缝与降级链测试去私有化

## 变更点

- 生产 `src/simulator/render/webgl/available.py`：`webgl_available` 增 keyword-only `probe` 注入参数（`WebglProbe` 类型别名，与 selection 的 `probes=`/`factories=` 缝同构）。缺省走真实 `_probe`；playwright 在场检查移入缺省分支——注入替身时跳过检查，编排测试不依赖浏览器环境。外部调用点（selection.py 默认 webgl 探测）零影响。
- 测试 `tests/simulator/render/webgl/test_webgl_available.py`：删除 `test_raster_probe_falls_back_to_swiftshader_when_hardware_webgl2_missing`（monkeypatch 生产私有 `_probe`，违反 tests/AGENTS.md 核心纪律 2），docstring 指向新文件。
- 新建 `tests/simulator/render/webgl/test_webgl_fallback.py`：分级降级编排纯注入测试（全环境可跑，无 skipif/无 GPU 串行组）——raster 硬件 WebGL2 不可用 → `SWIFTSHADER_LAUNCH_ARGS` 重探并取第二次结果（原用例迁移，`seen_args` 断言改用常量引用，修掉手写字面量）、两档皆不可用取第二次 reason、后端故障原样传播不重探（ADR 0025 决策 2）、硬件可用/显式 launch_args/pathtrace 三种不重探条件。
- 文档登记：`tests/AGENTS.md`（渲染分层——webgl 无浏览器清单加 test_webgl_fallback）、`tests/simulator/render/webgl/AGENTS.md`（首段三件离线 + 词典条目）、`src/simulator/AGENTS.md`（webgl/ 包描述加 probe 注入缝、测试清单加新文件）。

## 方案要点（相对 issue 复查建议的加强）

复查建议的 `probe=` 注入缝采纳；但其配套写法（fake 内仍转发 `_probe` 跑真浏览器）没有真正消除私有名字依赖——fake 还得 import `_probe`。改为按 tests/AGENTS.md 已登记的分层口径（test_selection「纯注入、全环境可跑」先例）拆层：编排逻辑 L1 纯注入锁序列与结果，「SwiftShader 档真浏览器可用」由既有 `test_swiftshader_raster_available` GPU 用例持续守护，两层合取等价旧单测且 CI 也能跑到编排分支。

## 测试结果

- `uv run pytest tests/simulator/render/webgl/test_webgl_fallback.py -v`：6 passed。
- `uv run pytest tests/simulator/render/ -q`：122 passed（含真 headless Edge GPU 件，本地全量口径）。
- `uv run ruff check` + `ruff format`：通过。

## 遗留

- 姊妹票 #1142（test_world_model.py 调私有 `_evaluate_suction`，同「测试触碰生产私有」纪律族）仍 open，跨模块未并入本 PR。
- #1095（同文件 `_is_edge_missing` 按文案分类疑点）仍 open，生产分类逻辑不动。
