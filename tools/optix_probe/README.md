# OptiX 生产 wheel 测量 harness

创建时间：2026-08-26（P0 探针）／2026-08-27 迁移为生产测量（#924）

贡献人：Embodied-Intelligence Contributors

## 定位

对应 issue #914 / #924。native/CUDA/NIS 实现已迁入生产 sidecar wheel
`native/simulator_optix`（distribution `embodied-simulator-optix`，import
`simulator_optix`）；本目录只保留正式测量 harness（`benchmark.py`）与历史证据：

- `results/`：#914 P0 探针实测证据（原样保留，生产重构不覆盖）。
- `results_production/`：#924 生产 wheel 复测输出（运行后生成）。

基准场景为 #914 P0 的 12 实例布局在 Python 侧复刻（桌面 + 托盘 + 六色方块），
视觉与性能口径不变；固定链路：路径追踪 -> OptiXDenoiser -> Neutral tone
mapping -> NIS/直出 BGR。

## 运行

仓库根执行（需 vsdev 提供 Windows 构建环境；先安装 OptiX 侧依赖）：

```powershell
vsdev uv sync --extra speech --extra dev --extra vision --extra webgl --extra optix
vsdev uv run --extra optix python tools/optix_probe/benchmark.py
```

- 四档命名档：`performance`（1536x1024/16spp/NIS x2）、`balanced`（2048x1365/8spp）、
  `quality`（2048x1365/16spp）、`reference`（3072x2048/16spp/无 NIS，只记录不判通过）。
- 正式门槛：performance/balanced/quality 平均与 P95 <=200ms 且六色检测 6/6。
- 输出：`results_production/results.json` + `results.md` + 每档 PNG。
- 复用根项目环境的 `embodied_agent.vision.opencv.detector.ColorDetector` 做六色闸。

## 构建 native wheel（原生验证闸）

见 [`native/AGENTS.md`](../../native/AGENTS.md)：wheel 构建、装轮测试与
FindOptiX 自动发现（标准安装无需 `OPTIX_ROOT` 环境变量）。

## 第三方代码

NVIDIA Image Scaling v1.0.3（MIT）随生产包保留在
`native/simulator_optix/third_party/nis/`，许可登记见
`docs/THIRD_PARTY_LICENSES.md`。
