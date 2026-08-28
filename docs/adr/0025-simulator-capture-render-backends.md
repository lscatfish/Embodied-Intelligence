# ADR 0025：仿真 CAPTURE 使用启动期选择的分级渲染后端

> 日期：2026-08-26
> 状态：已拍板（#909 grilling 会话）；决策 7/8 档名与运行时档位切换已落地（#961），缺省 backend 切 `auto` 待其人工业务闸（真实任务一三连读卡）通过

## 背景

WebGL pathtrace 在 3072×2048、16 采样、4 反弹下约需 4.2 秒，无法满足 CAPTURE
产品红线；#914 已证明 OptiX + OptiXDenoiser + NIS/全分辨率输出在本机
Blackwell sm_120 上存在稳态平均低于 200ms、P95 低于 220ms 的档位。继续维持单一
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
   `SimWorld` 原子生成不可变 `RenderSnapshot`，随即释放世界锁。快照同时冻结任务卡
   的规范化 sRGB RGB8 像素；原始上传字节只供 API 与布局存档。WebGL、OptiX、一帧内
   全部采样和后处理只消费快照，不在渲染途中读取可变世界或另走任务卡 HTTP 旁路。
5. OptiX 实现位于独立生产 sidecar wheel `native/simulator_optix`，主 Hatch wheel
   通过可选 extra 接入；生产源码不依赖 `tools/`。P0 探针只保留 benchmark 与证据，
   native/CUDA/NIS 实现迁入 sidecar wheel 后保持全仓唯一。
6. OptiX 首期只认证 Windows、OptiX 9.1.0、CUDA 12.9、MSVC 19.50 和 sm_120。
   项目对已实测的 MSVC 19.50 受限使用 `-allow-unsupported-compiler`；CUDA runtime
   静态链接进 wheel，部署只依赖兼容 NVIDIA 驱动。普通 CI 不构建该 wheel，相关 PR
   必须通过原生验证闸。
7. `render.backend` 与 `render.webgl.engine` 分离。旧 `render.engine` /
   `render.pt_samples` schema 不兼容删除，此破坏性配置变更随 v1.0.0 发布。#947
   任务卡自动契约与真实任务一三连读卡通过后，缺省 backend 改为 `auto`，OptiX 的
   `full_resolution`（3072×2048、16 spp、无 NIS）为首选默认档；旧名 `reference`
   直接删除，不保留兼容别名。
8. 运行期仍不切换 backend，但允许操作者在已选 OptiX backend 内切换命名档。
   新档 renderer 必须在后台构造、`prepare()` 和预热完成后，才在 CAPTURE 帧边界
   原子替换；失败保留旧档且不降级。面板“应用”只改运行态，“保存”才写
   `simulator.yaml`，“重置”通过同一热切路径恢复文件值。

## 理由与取舍

- 归一对象是渲染语义，不是实现：两个 adapter 共用渲染状态、快照、光照/材质定义、
  相机、畸变数学与任务卡规范像素，并以业务契约测试防漂移。
- 快照只在生成时持锁，避免慢速 WebGL 出图阻塞物理与运动；代价是 CAPTURE 表达请求
  开始时刻，而不是渲染完成时刻的世界。
- sidecar wheel 隔离 CUDA/OptiX 构建链，使无 GPU 环境仍可安装主包并走 WebGL；代价是
  native 变更需要普通 CI 之外的受支持机器验收。
- 首期不宣称支持未经实测的 NVIDIA 架构，避免能力探测放行后才在初始化阶段失败。
- 全分辨率档比 NIS 档保留更多任务卡文字细节；#914 探针为平均 186.474ms、P95
  213.352ms，#926 生产实现复测为 177.6/199.0ms，因此性能契约采用平均 ≤200ms、
  P95 ≤220ms，而不是为单次 213ms 尾延迟留口头例外。
- profile 热切采用候选先就绪再替换，代价是切档期间短暂并存两个 renderer/CUDA
  context；它换取在途 CAPTURE 不见半初始化状态，且失败时旧档仍可继续服务。

## 关联

- #909（父级实施票）、#947（任务卡与 auto 放行）、#960/#955/#961（函数级施工票）、
  #914（P0 性能探针）、#913（路线决议）、#915（NIS 选型）、#916（光照/材质参数
  唯一源）、#908（Neutral tone mapping）。
