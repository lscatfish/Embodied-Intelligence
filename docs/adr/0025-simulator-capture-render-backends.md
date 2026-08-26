# ADR 0025：仿真 CAPTURE 使用启动期选择的分级渲染后端

> 日期：2026-08-26
> 状态：已拍板（#909 grilling 会话）

## 背景

WebGL pathtrace 在 3072×2048、16 采样、4 反弹下约需 4.2 秒，无法满足 CAPTURE
渲染内核与降噪不超过 200ms 的产品红线；#914 已证明 OptiX + OptiXDenoiser + NIS
在本机 Blackwell sm_120 上存在多个平均值和 P95 均低于 200ms 的档位。继续维持单一
WebGL 实现无法同时满足性能、无 NVIDIA GPU 环境可运行和面板预览流畅三个目标。

## 决定

1. `SceneRenderer` 是 CAPTURE 渲染 seam，OptiX 与 WebGL 是两个 adapter；仅
   `src/simulator/render/` 局部采用接口可替换、组合根装配和启动期选择纪律，不把
   Agent 的流程动作规范全量施加给 simulator。
2. 仿真器启动期按 `OptiX -> WebGL pathtrace -> WebGL raster/SwiftShader` 选择一次
   CAPTURE 渲染后端。能力不可用可以进入下一档；后端被判可用后的初始化、预热或出图
   故障直接失败。运行期不切换后端。
3. 后端完成 `prepare()` 后仿真器才对外宣告就绪，正式 CAPTURE 不承担 context、
   pipeline、加速结构或浏览器着色器的冷启动成本。面板预览恒使用 WebGL raster，
   不进入 CAPTURE 后端选择链。
4. Python 侧以单一 `RenderState` 持有环境光、材质和畸变运行态；每帧从它与
   `SimWorld` 原子生成不可变 `RenderSnapshot`，随即释放世界锁。WebGL、OptiX、
   一帧内全部采样和后处理只消费该快照，不持有可变世界引用或各自同步状态副本。
5. OptiX 实现位于独立生产 sidecar wheel `native/simulator_optix`，主 Hatch wheel
   通过可选 extra 接入；生产源码不依赖 `tools/`。P0 探针只保留 benchmark 与证据，
   native/CUDA/NIS 实现迁入 sidecar wheel 后保持全仓唯一。
6. OptiX 首期只认证 Windows、OptiX 9.1.0、CUDA 12.9、MSVC 19.50 和 sm_120。
   项目对已实测的 MSVC 19.50 受限使用 `-allow-unsupported-compiler`；CUDA runtime
   静态链接进 wheel，部署只依赖兼容 NVIDIA 驱动。普通 CI 不构建该 wheel，相关 PR
   必须通过原生验证闸。
7. `render.backend` 与 `render.webgl.engine` 分离。旧 `render.engine` /
   `render.pt_samples` schema 不兼容删除，此破坏性配置变更随 v1.0.0 发布。OptiX 在
   完整语义对拍前仅显式启用，对拍通过后才允许成为 `auto` 缺省。

## 理由与取舍

- 归一对象是渲染语义，不是实现：两个 adapter 共用渲染状态、快照、光照/材质定义、
  相机与畸变数学，并以业务契约测试防漂移。
- 快照只在生成时持锁，避免慢速 WebGL 出图阻塞物理与运动；代价是 CAPTURE 表达请求
  开始时刻，而不是渲染完成时刻的世界。
- sidecar wheel 隔离 CUDA/OptiX 构建链，使无 GPU 环境仍可安装主包并走 WebGL；代价是
  native 变更需要普通 CI 之外的受支持机器验收。
- 首期不宣称支持未经实测的 NVIDIA 架构，避免能力探测放行后才在初始化阶段失败。

## 关联

- #909（父级实施票）、#914（P0 性能探针）、#913（路线决议）、#915（NIS 选型）、
  #916（光照/材质参数唯一源）、#908（Neutral tone mapping）。
