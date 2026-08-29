# 2026-08-29 渲染管线修复（#989/#990）

## 背景

issue #990 报告渲染异常（OptiX CAPTURE 图与前端/腕部相机大相径庭、无阴影），
issue #989 报告 auto 启动崩溃（headless Edge 出图超时）。主会话诊断实锤四个
独立根因，本分支统一修复。

## 修复内容

### R1（#990 主根因）：OptiX 主光面法线符号反向，主光自 #925 起恒灭

- `render/optix/params.py::_key_light_desc`：`normal = -direction / norm` 改为
  `direction / norm`。`direction = target − position` 已是「光源→目标」，取反
  后法线朝天，台面落在发光面背面：NEE 侧 `light_cosine = max(0, −dot(n,d))` 恒 0，
  miss 侧 BSDF 命中条件同样落空 → 主光贡献恒零，画面只剩环境光+腕部点光。
- 同修 OptiX 环境光下半球：bottom = top×0.5，对齐 WebGL PT 的
  GradientEquirectTexture bottomColor×0.5（原顶底同值）。
- 回归闸：`tests/simulator/render/optix/test_optix_gpu.py::
  test_optix_key_light_actually_lights_scene`——default vs sun_off（主光归零
  对照档，同环境光）全图均值差 ≥3.0（修复后实测 7.7，主光恒灭时 ≈0）。
  OptiX 专属：WebGL PT 的 IBL 环境占比大使均值差无区分度（实测 <1），
  三后端无法共用阈值；契约摆位白坯侧面在正顶视下无投影面积，台面在腕部光
  关时亮度 ~3/255（方向性阴影/侧面方案均不可行，诊断记录见会话）。
- `test_params.py` 修正：原断言 `normal·direction < 0`（法线背对照射方向）把
  bug 锁成预期，改为 > 0；`test_environment_flat_from_ambient` 随底部减半改为
  `test_environment_gradient_from_ambient`。

### R3（#989）：首帧全量纹理下发击穿 raster 10s 出图超时

- `scene/surface_texture.js`：RGB→RGBA 展开改 Uint32 视图一次写 4 字节、
  base64 解码改 `Uint8Array.from` 映射。**实测收益有限**（首帧 10.7s→12.3s
  口径内持平——耗时大头在 ~25MB base64 的 evaluate 传输与 Python 侧纹理
  生成，不在 JS 展开），保留理由是降低 JS 主线程占用峰值，非耗时修复。
- **回归教训**：第一版 Uint32 展开直接把 `Uint32Array` 传给
  `THREE.DataTexture`——内容字节级对拍一致，但 three/WebGL 期望与 format/type
  匹配的 `Uint8Array`，台面纹理全黑（raster 契约 §5「white_paper 显著更亮」
  反转暴露）。修复 = 同一 ArrayBuffer 的 Uint8Array 视图传给 DataTexture
  （零拷贝 + 类型匹配）。**教训：字节序对拍不足以验证 GPU 上传路径，
  纹理改动必须出真图看**。
- `render/webgl/renderer.py`：`_CAPTURE_TIMEOUT_RASTER_MS` 10s→60s——首帧
  prepare 要全量下发 ~19MB 表面纹理 + 存档卡图（单次 evaluate），实测 12.3s
  （默认布局）；稳态帧 ~0.2s，超时只覆盖首帧与真故障。**这是 989 的实际修复**。
- 注：989 与 backend 无关（auto/optix 同过预览 prepare），「optix 能启动」
  系临界竞态侥幸。

### R4（#990 附带）：面板观察窗材质永不生效

- 6154f719 收口跨后端契约时把「档案声明纹理但缺绑定」改为抛错，面板观察窗
  （无 Python 纹理下发通道）每轮轮询抛错被 catch 吞掉 → 桌面/托盘停在初始材质。
- `scene/materials.js::applyMaterials`：bindings 缺省（null）= 面板观感路径
  跳过纹理只换基体；出图页恒传 payload 字段（含空 {}）缺绑定仍抛错（严格性
  不松）。node 单测同步（空绑定抛错保留 + 面板路径不抛错新增）。

### 文档对齐（R2/R7）

- `simulator.yaml`：`full_resolution` 注释 16spp→2spp（#959 调档未回写）。
- `src/simulator/AGENTS.md`：清扫 #923 收口后的残留描述——robot_server 条目的
  `on_light_change` 回调、web 条目的渲染器 `set_lighting/set_materials/
  set_distortion/set_wrist_light` 实例方法（已删，现行 = RenderState 唯一运行态
  + 快照直传）、mount 条目 full_resolution 16spp、测试段三个面板端点测试的
  旧替身（LightingRecordingRenderer 等）描述、textures/ 已删的 paper/steel.js
  生成器描述、materials.js 纹理消费路径。

## 测试结果

- `ruff format`/`check`：干净
- node 单测 `tests/simulator/panel_js/*.test.mjs`：96 全过
- pytest 快测集（optix params/renderer、webgl texture_sync、render state）：43 全过
- `tests/simulator/render/` 非 GPU：98 全过；面板渲染路由（lighting/materials/
  distortion）：25 全过
- OptiX GPU：`test_optix_renderer_contract`（共享契约七节）+ 新主光闸：全过
- WebGL raster + PT 契约（GPU）：6 全过
- 端到端：`uv run embodied-sim` 三件套就绪（989 修复验证；prepare 12.3s < 60s）
- 修复后 OptiX full_resolution 出图（bj1 布局）：方向性阴影恢复、色彩/任务卡
  正常（data/diag_990/optix_fixed_fullres.jpg，本地 gitignore 目录）
- **预存在失败（与本 PR 无关，基线同挂）**：`tests/simulator/test_sim_cli.py`
  本机 11 挂 6 过（全为 run_sim 5s 就绪超时；主仓 building 基线复测同挂同集合，
  单进程 -n0 同挂）——已开 issue 跟踪，不阻塞本 PR。

## 遗留

- OptiX 与 WebGL 的绝对曝光/观感未统一（#990 评论记录了 pt/raster≈0.78、
  optix 偏暗的实测）；托盘打印纹 decal 与 finish.js 暗角/颗粒仅 WebGL 链路有；
  full_resolution 2spp 的观感质量待人工闸定夺是否回抬采样。
- 面板观察窗不显示表面纹理（观感路径跳过）——如需显示要开面板纹理通道
  （新特性，非本 PR 范畴）。
