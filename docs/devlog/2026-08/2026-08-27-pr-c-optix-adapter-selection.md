# 2026-08-27 PR-C：OptixRenderer 接入与启动期分级后端选择（#925）

## 交付内容

ADR 0025 分级渲染后端的 simulator 侧接入：OptiX adapter、结构化能力探测、启动期
CAPTURE 后端选择。缺省仍 `backend: webgl`；`backend: optix` + `render.optix.profile`
可现场显式启用；`backend: auto` 分级降级链逻辑完整（OptiX → WebGL pathtrace（硬件）
→ WebGL raster（硬件后再 SwiftShader））但不是缺省。

### 新增模块

- `src/simulator/render/availability.py`：`Availability` 冻结值对象
  （available/code/reason/details）+ 不可用码白名单（OptiX 侧 not_installed /
  no_driver / no_device / unsupported_arch / driver_too_old；WebGL 侧
  playwright_missing（补充码）/ edge_missing / webgl2_missing /
  pathtrace_unsupported）。
- `src/simulator/render/optix/available.py`：`optix_available()` 消费 wheel 公开
  `probe_runtime()`，按**结构字段**分类（不匹配 reason 措辞）：`cuda_driver_api`
  空 = cuInit 未通过 → no_driver；`compute_capability` 空 → no_device；非 12.0 →
  unsupported_arch；driver CUDA 接口主版本 < 12（静态链接 CUDA 12.9 运行时的小
  版本兼容下限）→ driver_too_old。坏 wheel/ABI/异常/自相矛盾数据 →
  SimulatorError（后端故障不降级）。不构造 renderer、不读 OPTIX_ROOT/CUDA_PATH。
- `src/simulator/render/optix/params.py`：snapshot → native 描述唯一映射
  （renderer 与测试同源，禁止复制位姿/材质组装）：
  - 静态场景 = 三个单位网格基元（cube 12 三角/quad 2 三角/prism 16 边形近似
    圆柱）+ 材质目录（激活表面材质 baseColor sRGB→线性 + 六色贴纸 + 固定色）；
    实体尺寸全部经实例 3×4 仿射缩放实现（与 JS buildEntities 同构）；
  - 逐帧实例 = 台面 + 托盘板 + 6 槽色块（R(−yaw) 局部补偿）+ 6×(方块白坯本体 +
    局部 +Z 彩色贴纸) + 2 任务卡 + 工具头三件（法兰盘/吸盘柱/吸嘴，轴向对齐
    四元数同 three.js setFromUnitVectors）；**相机盒不进场景**（native 无背面
    剔除，光心在盒内会全图拍盒子内壁；WebGL 由 FrontSide 裁剪同观感）；
  - 相机 = CameraFrame eye/u/v/w × tan 半角（PR-A 预留的基向量直接消费）；
  - 光照语义映射：主光 → 0.5m 矩形面积光（法线朝 target，emission = 线性色 ×
    intensity × key_intensity_scale，default 档 = P0 标定值 6.5）；环境 → miss
    渐变平铺（ambient × env_intensity_scale，default 0.39）；腕部光 → 相机光心
    点光（0xfff2e0 × 0.8 × 0.0225 ≈ P0 标定量级 0.018）；材质金属度/粗糙度/
    纹理与镜头畸变不进 PR-C（native 只有 Lambertian 漫反射；对拍归 PR-D）；
  - 六色表与 JS entities.js COLOR_RGB 单一源锁定（test_params 解析 JS 文件比对，
    防跨语言漂移）。
- `src/simulator/render/optix/renderer.py`：`OptixRenderer(SceneRenderer)`——构造
  只解析命名档并创建 NativeRenderer（懒导入 wheel，未装 optix extra 不影响
  import）；prepare 转静态场景 + 同 snapshot 预热一帧；render 逐帧转换直出 BGR；
  **材质档案变化自动重 prepare**（SBT 烘焙材质，面板切材质下一帧生效；光照是
  逐帧参数无需重建）；render_jpeg 基类 cv2 编码；close 幂等。未 prepare 直接
  render 显式报错。
- `src/simulator/render/webgl/available.py`：`webgl_available(page_url, engine,
  launch_args=None)` 经 HeadlessBrowser 拉临时出图页读
  `window.__renderCapabilities` 后完整关闭；pathtrace 只探硬件（SwiftShader 物理
  排除）、raster 硬件 WebGL2 不可用以 `--use-angle=swiftshader
  --enable-unsafe-swiftshader` 重探；显式 launch_args 单次探测（测试用）。
- `src/simulator/render/webgl/browser.py`：`HeadlessBrowser` 新增只读 `launch_args`
  与 `evaluate(expression)`（与 capture 同队列线程化，请求队列泛化
  (kind, payload, result_q)）。
- `src/simulator/web/static/capture.js`：页面加载时置
  `window.__renderCapabilities`（WebGL2 / EXT_color_buffer_float +
  OES_texture_float_linear / UNMASKED_RENDERER_WEBGL / 失败原因；软件渲染器标记
  pathtrace 不可用）。
- `src/simulator/render/selection.py`：`select_capture_renderer(config, page_url,
  initial_snapshot, probes=, factories=)` 唯一选择入口——候选链 backend=optix/
  webgl 严格单档、auto 三档分级；严格 unavailable 立即 SimulatorError；auto
  only-unavailable 降级、全不可用逐档列错误；probe 可用后构造/prepare 失败原样
  抛（先 close 半初始化 adapter）；返回已 prepare adapter。

### runner 生命周期重排（#925）

配置/world/布局/RenderState → 面板预览 raster adapter + CaptureService → 面板
静态服务先起 → **预览 prepare** → CAPTURE 选择（初始快照喂选择：probe→构造→
prepare，`asyncio.to_thread` 下放）→ capture CaptureService → vision server 才
创建（CAPTURE 服务是其构造依赖）→ robot/vision TCP → ticker → on_started；
任一步失败单一 finally **按已创建资源逆序清理**（ticker → vision → robot →
capture → 预览 → 面板）。`capture_renderer` 注入缝保留（= 调用方已选定，
跳过选择）。simulator.yaml render 节注释同步（optix/auto 语义）。

## 本机实测（RTX 5060 Laptop / OptiX 9.1.0 / CUDA 12.9 / sm_120）

- OptiX 端到端：optix_available → ok（GPU/cc 12.0 证据）；backend=optix 真实
  选择 + prepare 666ms（含 native 冷启动与预热帧）；render 3072×2048 BGR；
  面板切白纸材质下一帧自动重建 SBT（画面均值 108→159，物理正确变亮）；
  六色检测 6/6 全命中（方块贴纸 + 托盘槽色块）。
- 全量 `uv run pytest tests/simulator/ -q --timeout=220`（xdist 生产配置）：
  **410/411 通过，106s**；唯一失败 `test_yaw_animator.py::test_duration_floor_and_speed`
  为墙钟节奏断言在全量并行负载下的既有脆弱用例（单跑 3.2s 通过，与本票无关，
  已另开 issue）。
- `node --test tests/simulator/panel_js/*.test.mjs`：81/81。
- 真实浏览器探测：硬件 raster/pathtrace ok；SwiftShader raster ok（renderer 字符串
  证据）；SwiftShader + pathtrace → pathtrace_unsupported（软件渲染器物理排除，
  JS capability 层拒绝）。

## 排障记录（本 session 两个真实缺陷，值得留档）

1. **params._compose 布局混用**：`_transform` 输出行交错 3×4（每行 3 旋转 + 1
   平移），`_compose` 初版却按「前 9 旋转 + 后 3 平移」切片——首次真实冒烟整图
   纯灰（几何全部退化）。修为 `reshape(3,4)` 按行切片。教训：纯函数单测锁不住
   布局约定，端到端出图冒烟是唯一可信验收。
2. **相机盒自遮挡**：以相机光心为中心的相机盒在 native 路径追踪（无背面剔除 +
   raygen tmin 1mm）下把整幅图变成盒子内壁的青蓝色；WebGL 侧 three.js
   FrontSide 背面剔除使盒体本就不可见——剔除该实例恰与 WebGL 观感一致。
3. **selection 默认 webgl 探测漏传 page_url**（引发全量假死）：候选链调用
   `webgl_available(engine)` 漏了首参 page_url，生产 webgl 路径启动即 TypeError，
   run_sim 任务静默死亡（异常被任务持有无人取）→ 测试侧轮询等超时 →
   pytest-timeout 线程法转储触发原生 access violation → worker 崩溃 → xdist
   控制器永等回报 → **全 suite 假死 15 分钟**。此前 smoke 只走 optix 档、
   单元测试全用注入 probe，恰好双双绕过该路径。已修（选择器内把 page_url 绑定
   成 (engine) 单参形态）并加回归测试锁定。教训：默认依赖与注入替身的**签名
   契约**必须有测试打到真实默认路径。
4. **测试文件同名冲突**：`render/optix/test_available.py` vs
   `render/webgl/test_available.py`、`render/optix/test_renderer.py` vs 顶层
   `test_renderer.py`（无 `__init__.py` 的测试树按 basename 导入）——全树收集
   import mismatch，xdist 下收集中断演变成挂死。按既有前缀惯例改名
   `test_optix_available.py`/`test_optix_renderer.py`/`test_webgl_available.py`。

## 遗留 / 下一步

- PR-D（#926）：auto 缺省切换 + WebGL/OptiX 画质对拍（材质金属度/纹理、畸变、
  腕部光精确标定、环境渐变色差）。
- `test_yaw_animator` 节奏断言负载敏感（另开 issue，非本票）。
