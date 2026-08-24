# 仿真器拟真渲染：路径追踪出图引擎（用户目标「分不清楚真假」，2026-08-24）

日期：2026-08-24。分支 `feat/sim-pathtrace-realism`（基于 sim）。设计思想/调参方法论/
性能预算见 `docs/design/12-simulator-realistic-rendering.md` §8（主会话已更新）；本日志
记录施工事实、实测数字、踩坑与遗留。**分工纪律**：管线接线/程序纹理由子代理完成，
光照强度/观感/验收由主会话对照真机参照图目测定稿（#743 口径，§8.2 照明一致性纪律）。

## 修改文件

| 文件 | 变更 |
| --- | --- |
| `docs/design/12-simulator-realistic-rendering.md` | 主会话更新：新增 §8 路径追踪出图引擎（引擎分工/技术形态/实测性能/踩坑/程序纹理/测试增量），§2.1/§5 演进口径同步（本文档不重复） |
| `simulator.yaml` | 新增 `render:` 节（`engine: pathtrace` / `pt_samples: 16`，带注释；只作 CAPTURE 启动配置，面板预览恒光栅） |
| `simulator_materials/{white_paper,tray_default,painted_steel}.json` | 新增可选 `texture` 键声明纹理族（white_paper→paper、tray_default→paper、painted_steel→steel；reflective 无） |
| `src/simulator/config/mount.py` | `_KNOWN_SECTIONS` 加 `render`；`RenderConfig` dataclass + `load_render_config()` + `RENDER_ENGINES=("raster","pathtrace")` 白名单 + `DEFAULT_PT_SAMPLES=16`（默认引擎 pathtrace） |
| `src/simulator/render/webgl/renderer.py` | WebGLRenderer 构造参数加 `engine`/`pt_samples`/`capture_timeout_ms`（缺省按引擎分档：光栅 10s / 路径追踪 120s），render_jpeg 把引擎与采样数放进 CapturePayload |
| `src/simulator/render/webgl/protocol.py` | CapturePayload 加 `engine`/`pt_samples` 字段 |
| `src/simulator/runner.py` | CAPTURE 渲染器引擎/采样数 = `load_render_config()`；面板预览渲染器恒 `engine="raster"` |
| `src/simulator/web/static/capture.html` | importmap 新增三行：Pass.js / three-mesh-bvh / three-gpu-pathtracer |
| `src/simulator/web/static/capture.js` | 新增 `window.__scene` 调试钩子（CDP evaluate 排障） |
| `src/simulator/web/static/scene/entities.js` | 方块从 BoxGeometry 六材质数组改为「组 = 白色本体 Box（单材质）+ 局部 +Z 彩色贴纸面片（抬 0.1mm）」；拖拽语义挂组；方块细颗粒贴图 |
| `src/simulator/web/static/app.js` | 射线检测改递归 + 命中向上归一到组；setHighlight 改 traverse + 通用 emissive（顺带修复 PR-2 材质迁移后高亮静默失效） |
| `src/simulator/web/static/scene/index.js` | renderCapture 统一出图链（场景→收尾→畸变→画布）；pathtrace 引擎分支懒建（动态 import）；投影矩阵后同步 projectionMatrixInverse；applyView 首帧挂托盘打印纹 decal |
| `src/simulator/web/static/scene/distortion.js` | 重构为 `ensureTarget(w,h)` + `warpToCanvas(renderer, payload)` 两半段（供收尾 pass 串联），旧 renderDistorted 复合接口已删 |
| `src/simulator/web/static/scene/materials.js` | parseProfile 返回值新增 `texture` 字段（缺省 null）；applyMaterials 档案声明纹理族时经 textures/ 注册表挂贴图（动态 import，族名非法抛错） |
| `src/simulator/web/static/scene/pathtrace/` | 新增：`index.js`（WebGLPathTracer 单发出图编排：stableNoise 确定性噪点/编译闸 triggerAndWaitCompile/腕部光开·关双变体预热）、`lights.js`（PT 光配装：环境光层→GradientEquirectTexture IBL、主光→ShapedAreaLight 矩形面积光 0.5m 见方，换算系数 ENV_INTENSITY_SCALE=0.65 / KEY_INTENSITY_SCALE=6.5）、`post.js`（glslSmartDeNoise 智能降噪 pass） |
| `src/simulator/web/static/scene/textures/` | 新增：`prng.js`（确定性噪声基元）、`paper.js`（纸纹理 + 粗糙度扰动图）、`steel.js`（喷漆钢板 albedo + 橘皮法线图）、`grain.js`（方块细颗粒）、`tray_print.js`（托盘槽位同心方环打印纹 decal，版式纯函数 trayRingLayout）、`index.js`（纹理族注册表 TEXTURE_FAMILIES=["paper","steel"] + surfaceMaps/blockGrainMaps + 缓存） |
| `src/simulator/web/static/scene/post/finish.js` | 新增：镜头收尾 pass（暗角 12% 角部衰减 + 固定模式颗粒 ±0.003 线性域，两引擎共用） |
| `src/simulator/web/static/vendor/` | three r170→r185（three.module.min.js + 新增核心件 three.core.min.js 依赖）；新增 Pass.js、three-gpu-pathtracer 0.0.24（src/ 全树 + LICENSE）、three-mesh-bvh 0.9.14（src/ 全树 + LICENSE） |
| `tests/simulator/render/webgl/test_pathtrace_renderer.py` | 新增：PT 语义五连（形状/dtype、世界状态不变、六色色域命中（3×3 中位滤波）、ambient_only 显著暗于 default、腕部光开/关亮度显著不同），低采样口径（pt_samples=4），skipif(webgl_available()) 同守卫 |
| `tests/simulator/render/webgl/test_protocol.py` | CapturePayload.engine/pt_samples 序列化断言 |
| `tests/simulator/panel_js/textures.test.mjs` | 新增：prng 确定性/值域 + trayRingLayout 版式（与 applyView 同变换） |
| `tests/simulator/test_mount_config.py` | 新增 render 节加载单测（缺省/读取/非法引擎/非法采样数/未知键） |
| `tests/simulator/test_sim_cli.py` | 替身渲染器兼容 engine/pt_samples 构造参数；新增引擎接线断言（CAPTURE = render 节配置、面板预览恒 raster） |
| 文档同步 | `src/simulator/AGENTS.md` / `src/simulator/web/README.md` / `src/simulator/README.md` / `tests/AGENTS.md` / `docs/THIRD_PARTY_LICENSES.md` / 本日志 |

## 新增/变更的功能点

- **路径追踪出图引擎为 CAPTURE 默认**（three-gpu-pathtracer 0.0.24，WebGL2 计算着色器
  蒙特卡洛路径追踪 + three-mesh-bvh BVH 加速）：矩形面积光连续半影软阴影（0.5m 见方 @
  1.5m 高，对 30mm 方块 ~1cm 级半影，对照参照图）+ IBL 环境光 + N 采样蒙特卡洛累积 +
  glslSmartDeNoise 智能降噪；stableNoise 锁定噪点种子——同世界状态重复出图结果确定。
  照明一致性纪律：预设表唯一数据源仍是 `scene/lights.js` LIGHTING_PRESETS，PT 只做物理
  映射（ambient→环境贴图 ×0.65、sun→面积光 ×6.5，主会话目测定稿）；腕部光 SpotLight
  两引擎共用（PT 原生 MIS 采样，开关语义不变）。
- **`render` 节配置**：`simulator.yaml` `render:`（engine / pt_samples），`mount.py`
  `load_render_config()` + `RenderConfig`，引擎白名单 `RENDER_ENGINES` 服务端单一来源；
  **只作 CAPTURE 渲染器启动配置**——面板预览渲染器恒 raster（交互轮询路径），运行期无
  切换通道（改 yaml 重启生效）。
- **程序纹理体系**（全部程序化、种子确定、不入库位图）：纸（白纸铺面/托盘 A4 纸共用族，
  纤维颗粒 + 低频斑驳 + 浅渍）、喷漆钢板（fbm 高场 → Sobel 梯度转法线图的橘皮纹 +
  albedo 细斑点）、方块细颗粒（近白 ±1.5% 扰动，不动检测色域）、托盘槽位同心方环打印纹
  decal（10 层嵌套、0.4mm 线宽、alpha 0.7，版式纯函数 `trayRingLayout` 与 applyView
  同变换）。纹理族经 `simulator_materials/*.json` 可选 `texture` 键声明，`textures/`
  注册表统一装配（族名非法抛错）。
- **镜头收尾 pass**（`scene/post/finish.js`，两引擎共用）：暗角（cos⁴ 近似，角部衰减 12%）
  + 传感器固定模式颗粒（逐像素坐标哈希，±0.003 线性域），在线性域应用；出图链 =
  场景/PT →（降噪）→ 收尾 →（畸变 warp）→ 画布。
- **three vendor r170 → r185**：r185 起 three.module.min.js 依赖同目录 three.core.min.js
  （新增核心件）；同批 vendor Pass.js（examples 后处理基类）、three-gpu-pathtracer 0.0.24、
  three-mesh-bvh 0.9.14；capture.html importmap 新增三个映射。
- **方块拆组**（多材质网格兼容）：路径追踪场景合并器对多材质网格材质索引错位（实测托盘板
  染红、方块顶面全白），拆为「白色本体 Box 单材质 + 局部 +Z 彩色贴纸面片」是两引擎共用的
  唯一正确形态（真机方块本就是白坯 + 顶面贴面，语义反而更真）；issue #503 彩色面绑定局部
  +Z 物理面语义不变。**面板修复**：射线检测改递归 + 命中向上归一到组；setHighlight 改
  traverse + 通用 emissive（顺带修复 PR-2 材质迁移后高亮对 Standard 材质静默失效）。

## 性能实测（RTX 5060 Laptop @ 3072×2048）

- **路径追踪 ~155ms/采样**（场景 ~3k 三角形、4 反弹、filterGlossyFactor 0.5）：
  8spp ≈ 1.4s、16spp ≈ 3.3s（含 setScene/降噪/收尾）、32spp ≈ 5.2s；
- **着色器异步编译 ~10s/变体**（KHR_parallel_shader_compile），首帧一次性；可见灯数量
  变化（腕部光开/关）触发重编译——引擎首帧预热腕部光两个变体，DO_00 运行时切换零停顿；
- 光栅路径 ~50-80ms/帧不变；出图超时按引擎分档（光栅 10s / 路径追踪 120s，首帧编译 +
  双变体预热 ~25s + 采样累积）。

## 测试结果

- `uv run pytest tests/simulator/ -v`：**336 passed**（含真实 headless Edge 的
  test_pathtrace_renderer.py PT 语义五连真跑非 skip）；
- `node --test tests/simulator/panel_js/`：**85 passed**（含新增 textures.test.mjs）；
- `uv run pytest tests/embodied_agent/e2e/ -v`：**7 passed**（联动三件套回归）；
- `uv run ruff check src/ tests/` 与 `uv run ruff format src/ tests/`：通过。

## 踩坑记录（详见设计文档 §8.4）

1. **异步编译闸**：`WebGLPathTracer.renderSample()` 在材质着色器异步编译期间静默跳过采样
   （累积 0、出图全黑无报错）——必须 setScene 后「打一发触发编译 → 让出事件循环等
   `isCompiling` 归零 → 再正式累积」（`triggerAndWaitCompile`）。
2. **多材质网格材质索引错位**：路径追踪场景合并器每网格只产一组（materialIndex = 网格
   序号）而材质数组按材质数摊平——方块 BoxGeometry 六材质数组会让其后全部网格材质索引
   整体漂移。仿真场景全部网格必须单材质（方块拆组）。
3. **`projectionMatrixInverse` 不随 `projectionMatrix.fromArray` 自动更新**：光栅只读
   projectionMatrix，PT 用逆矩阵反推视线——不手动同步会停在 createScene 初始 55° 视场
   的旧逆矩阵上（画面整体缩向中心 27%）。renderCapture 设投影矩阵后必须成对更新。
4. **canvas UV 翻转**（tray_print.js decal）：CanvasTexture `flipY=true` 使 canvas 行 0
   对 v=1（局部 +y 顶），局部 y 轴须翻转映射（canvas 行向下 = 局部 y 向下），否则托盘
   打印纹版式上下颠倒。

## 遗留

- 真机基准照片补拍（#745）到位后，按同显示变换口径复核 PT 光配比（环境/主光强度系数
  0.65 / 6.5 是主会话对照现有参照图的初值）；
- 方块边缘倒角 / 环境外景（桌外房间）未做（低 ROI）；
- 路径追踪下面板预览保持光栅（帧率优先，交互路径不吃路径追踪耗时）。
