# 2026-08-25 测试性能：test_webgl_renderer 提 module 级共享渲染器（#891）

## 背景

#889 已把 `test_pathtrace_renderer.py` 提为 module 级共享渲染器，全量墙钟
194.25s → 141.66s。同型问题残留在 `test_webgl_renderer.py`（函数级 fixture，
每用例独立 launch/close 一个 headless Edge）。本次全量实测（32 核 `-n auto`）：

- 非 webgl 全集并行仅 **35.4s**；webgl_gpu 串行链 ≈ **106s**（占全量墙钟 75%）——
  **瓶颈是 webgl_gpu 链本身**，不是用例分布。
- 链内 `test_webgl_renderer.py`：call 4.3s + **teardown 20.2s = 2×10.1s**——headless
  Edge `browser.close()` 在全量负载下卡满 `HeadlessBrowser.close` 的
  `join(timeout=10)` 预算（`src/simulator/render/webgl/browser.py`）。隔离跑
  （`-n 1`）时 teardown 仅 0.5s → 每次起/关浏览器的成本才是链上冗余。
- 编组缝隙：`tests/simulator/test_mount_config.py` 的真 WebGLRenderer 用例
  （preview 768×512 接线）未标 `xdist_group("webgl_gpu")`，跑在负载均衡 worker 上，
  与串行链抢 GPU 的隐患（同 #733 教训）。

## 根因探针（关键转弯）

初版按 #889 同款直接提 module 级共享（面板仍用 async 版
`start_panel_server`，随装配 `asyncio.run` 关闭而终止）→ **单文件 4/9 失败**，
全部为 `capture()` 10s 超时（「headless Edge 未在限时内返回图像」），且失败恰好是
共享实例最早的用例。控制组（原版 building 同文件）9 passed in 21.49s——环境正常，
失败确由改动引入。

定位：raster 出图页**每帧经 `/api/cards/{slot}/image` 拉任务卡贴图**
（`src/simulator/web/static/capture.html` 注释 + `create_panel_app` 路由）——面板
服务死则 evaluate 挂起踩超时。**pathtrace 场景程序化渲染不拉贴图，故 #889 同模式
可过；raster 依赖面板，#889 模式对 raster 不成立**（#889 未覆盖此差异，本次实测
坐实）。

## 变更（测试侧，不动生产）

1. `tests/simulator/render_testkit.py`：新增 `start_panel_server_thread()` /
   `stop_panel_server_thread()`——uvicorn 跑独立线程，生命周期不绑调用方事件循环。
   module 共享 fixture 用它，装配的 `asyncio.run` 关闭后面板存活至 teardown，出图页
   `/api/cards` 拉贴图全程有效。async 版保留（preview / capture_page 独立实例与
   pathtrace 仍用，各在其 loop 内配对）。
2. `tests/simulator/render/webgl/test_webgl_renderer.py`：`webgl_renderer` 提为同步
   module 级共享（#889 已验证模式：同步 fixture 内装配+预热一次 `asyncio.run`，
   不经 pytest-asyncio loop——其 1.4 的 function 级测试 loop 无法承载 async module
   fixture，实测 worker 崩死）。装配用线程版面板。新增 `_reset_baseline()`：共享渲染
   器有状态（lighting/wrist/distortion/materials），7 个共享用例渲染前自复位基态再
   设自己要测的状态——顺序无关、自描述（#889 先例扩展：materials/distortion 用例
   后必须复位，否则污染后续出图）。依赖构造缺省光态语义（capture_page）与不同分辨
   率（panel_preview 768×512）的 2 用例保留独立实例。
3. `tests/simulator/test_mount_config.py`：`test_run_sim_panel_frame_uses_preview_
   resolution` 补 `pytest.mark.xdist_group("webgl_gpu")`（堵编组缝隙）。

## 测试结果

- 单文件（`-n 1`）：原版 **21.49s** → 共享 **8.94s**（9 passed，**-58%**；浏览器只启动
  一次，无 10s 卡死 teardown）。
- webgl 全集（render/webgl + e2e + e2e_assembly + mount_config，组内串行）：
  **77 passed in 100.18s**（与 #889 后 webgl 全集 101.06s 持平——链大头是 pathtrace
  setup ~31.7s + 渲染 ~21s、e2e rig ~20s，webgl_renderer 省下的 ~14s 被链内吸收，
  链墙钟基本不变）。
- 全量（worktree，`-n auto`）：**2019 passed / 21 skipped in 125.88s**，墙钟比基准
  （141.66s，2033 passed / 7 skipped）**省 ~15.8s（-11%）**；webgl 组链不再出现
  2×10.1s teardown 卡死。skip 增量 14 个为 worktree 全新 checkout 缺本地 gitignore
  资产（`speech_models/` 等，模型文件类在线性守卫），非本改动回归（同 #889 记录）。

## 遗留

- **观察项：`test_pool_regression.py` 全量并发下部分用例 10~22s**（单独 `-n 1` 跑
  19 passed in 1.75s，单用例 0.05s）——全量满载形态的负载抖动/停顿，与本次改动无
  因果链（不涉 vision/pool 路径）。若后续复现，单独治理（抽负载、查停顿源）。
- 浏览器会话级共享（browser pool）未做：本 PR 只收敛单文件浏览器启动；跨文件共享
  Edge 会话 + CPU 并行渲染可行性按 #891 计划在独立 worktree 探索（见
  `docs/devlog/2026-08/2026-08-25-测试性能-CPU并行渲染探索.md` 或后续日志）。
- #733 遗留「task2 ALL_DONE wait 条件拆细」未落地，本轮全量不挂。