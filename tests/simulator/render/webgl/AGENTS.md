# tests/simulator/render/webgl/ — WebGL 渲染后端测试（光栅/路径追踪/协议/能力探测）

GPU 语义测试（raster 与 pathtrace 两件）在真实 headless Edge 上执行共享契约（`render/contract.py`），三件离线测试锁纯数学、增量同步与分级降级编排；skipif 守卫 `render_testkit.webgl_available()`（playwright 可 import 且系统 Edge 存在）+ `xdist_group("render_gpu")` 与 OptiX GPU 测试同组串行，登记见 tests/AGENTS.md。

## 文件词典

- `conftest.py` — 把 tests/simulator/ 加入 sys.path，复用 render_testkit（FakeJpegRenderer / webgl_available / start_panel_server）。
- `test_pathtrace_renderer.py` — 路径追踪出图引擎语义（#923 快照架构 + #908 Neutral tone mapping 回归 + #926 收敛共享契约）：真实 headless Edge + PT 引擎（采样数 16 与生产默认一致）执行共享契约七节，锁「拟真 + tone map 不破好识别默认场景」红线；#948 显式 renderOrder 固定主光→腕灯灯纹理顺序；`pt_renderer` module 级共享（浏览器启动 + PT 着色器编译只付一次，#889）。
- `test_protocol.py` — WebGL 出图协议纯数学 L0（无浏览器可跑）：view_matrix 组装与 CapturePayload.from_snapshot 字段映射（Python↔JS 矩阵约定单一来源的 Python 侧防线，#752 风险登记；JS 侧矩阵组装由 panel_js/scene_math.test.mjs 锁）；光照完整定义/腕部光参数/材质档案/畸变直传 JS 的映射（#923）。
- `test_texture_sync.py` — WebGL 任务卡纹理增量同步（webgl/renderer.py L1，#960）：{slot: fingerprint} 已发送表——首帧全量下发、内容不变零重复 RGB 传输、换图下一帧只发变化槽、浏览器任务失败不提前提交指纹；替身只伪造浏览器 I/O，快照组装走生产 RenderState.snapshot。
- `test_vision_webgl.py` — 视觉 TCP 服务端 + WebGL 渲染链路回归（#406/#752）：真实 WebGLRenderer 出图下 CAPTURE 按法兰位姿出图（两帧内容显著不同）、HSV 检测检出、detect_blocks 全链路（真实 VisionService + OpenCVDetectBackend + 全局相机模型，不经修改直连）解算基坐标；协议层用例留在 tests/simulator/test_vision_server.py；面板服务经 start_panel_server 托管出图页。
- `test_webgl_available.py` — WebGL 能力探测（#925/ADR 0025）：真实 headless Edge 读出图页 capability——硬件 raster/pathtrace、SwiftShader raster（显式 flags 单次探测）、SwiftShader 对 pathtrace 物理排除（软件渲染器一帧分钟级，capability 层拒绝 pathtrace_unsupported）。
- `test_webgl_fallback.py` — webgl_available 分级降级编排（#1150，无浏览器可跑）：probe 经 `webgl_available(probe=)` 注入缝替换为脚本化替身——raster 硬件 WebGL2 不可用以 SWIFTSHADER_LAUNCH_ARGS 重探并取第二次结果、pathtrace/显式 launch_args/硬件可用时不重探、后端故障原样传播不降级（ADR 0025 决策 2）；SwiftShader 档真浏览器可用性由 test_webgl_available.py 守护，两层合取覆盖降级链。#1095 误分类回归：缺省 `webgl_available`（不注入 probe）替换公开 `HeadlessBrowser`（只伪造浏览器 I/O）跑真实 `_is_edge_missing` 分类——`Executable doesn't exist` 文案 → edge_missing；已装 Edge 拉起故障（文案含 msedge、无缺失信号）→ SimulatorError 后端故障不降级。
- `test_webgl_renderer.py` — WebGL 光栅出图语义（#752/#923/#926）：真实 headless Edge（raster 引擎）执行共享契约七节 + WebGL 专属面板预览低分辨率出图；面板服务线程版保活（#891：raster 出图页每帧经 /api/cards 拉任务卡贴图，面板死则 evaluate 挂起），出图走生产 CaptureService，契约摆位由 make_contract_rig 提供（六方块条带正上方悬停，每色恰 1 检出可判串色）。

---
写/改测试前先读 [`tests/AGENTS.md`](../../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
