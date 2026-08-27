# OptiX 生产 wheel 测量 harness

创建时间：2026-08-26（P0 探针）／2026-08-27 迁移为生产测量（#924）

贡献人：Embodied-Intelligence Contributors

## 定位

对应 issue #914 / #924 / #926。native/CUDA/NIS 实现已迁入生产 sidecar wheel
`native/simulator_optix`（distribution `embodied-simulator-optix`，import
`simulator_optix`）；本目录只保留正式测量 harness（`benchmark.py`）与历史证据：

- `results/`：#914 P0 探针实测证据（原样保留，生产重构不覆盖）。
- `results_production/`：#924 生产 wheel 复测输出（P0 12 实例复刻场景，原样保留）。
- `results_pr_d/`：#926 默认档裁决测量（生产 `RenderSnapshot` fixture——与
  tests/simulator/render/contract.py 契约摆位同款）。**图像产物不入库**（一次性
  debug 图，`results_pr_d/**/*.png|jpg` 已 gitignore）；数字结论在
  `results.md`/`results.json`，人工拟真闸五张样图（WebGL pathtrace + OptiX 四档，
  默认世界初始拍照位）的裁决结论回写 issue #926。

#926 起 benchmark 直驱生产链路（`OptixRenderer`，Python `SceneRenderer.render()`
入口），不再复刻 P0 场景；固定链路：路径追踪 -> OptiXDenoiser -> Neutral tone
mapping -> NIS/直出 BGR。#926 实测结论（RTX 5060 Laptop/sm_120）：performance
49.7/53.9ms、balanced 61.6/67.8ms、quality 86.2/97.2ms（mean/P95）红线全过、
六色 6/6；人工拟真闸因任务卡纹理缺陷（#947）不过，缺省保持 `backend: webgl`。

## 运行

仓库根执行（需 vsdev 提供 Windows 构建环境；先安装 OptiX 侧依赖）：

```powershell
vsdev uv sync --extra speech --extra dev --extra vision --extra webgl --extra optix
vsdev uv run --extra optix python tools/optix_probe/benchmark.py
```

- 四档命名档：`performance`（1536x1024/16spp/NIS x2）、`balanced`（2048x1365/8spp）、
  `quality`（2048x1365/16spp）、`reference`（3072x2048/16spp/无 NIS，只记录不判通过）。
- 正式门槛：performance/balanced/quality 平均与 P95 <=200ms 且六色检测 6/6
  （帧间微移 ±1mm 触发逐帧 IAS 更新；快照组装/JPEG/TCP 不计；冷启动分段另录）。
- 输出：`results_pr_d/results.json` + `results.md`（默认档裁决表）+ 每档 PNG（PNG 不入库）。
- 复用根项目环境的 `embodied_agent.vision.opencv.detector.ColorDetector` 做六色闸。
- **三闸裁决**：候选默认档须同时过自动契约（pytest `optix_gpu` 组）、本表红线与
  人工拟真（#743 纯人工，回写 issue）——三闸齐过才切缺省 auto（#926）。

## 构建 native wheel（原生验证闸）

见 [`native/AGENTS.md`](../../native/AGENTS.md)：wheel 构建、装轮测试与
FindOptiX 自动发现（标准安装无需 `OPTIX_ROOT` 环境变量）。

## 第三方代码

NVIDIA Image Scaling v1.0.3（MIT）随生产包保留在
`native/simulator_optix/third_party/nis/`，许可登记见
`docs/THIRD_PARTY_LICENSES.md`。
