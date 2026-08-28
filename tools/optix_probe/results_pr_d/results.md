# OptiX 默认档裁决测量（PR-D / #926）

- 系统：Windows-11-10.0.26200-SP0；Python：3.13.7
- GPU/驱动：NVIDIA GeForce RTX 5060 Laptop GPU（sm_120，驱动 592.01）
- 认证工具链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86，OptiX SDK 9.1.0，NIS v1.0.3
- 测量入口：Python `SceneRenderer.render()`（快照→desc 转换 + native 路径追踪/NIS → BGR host buffer）；
  JPEG/TCP 不计；快照组装在计时外；帧间微移 ±1mm 触发逐帧 IAS 更新（对拍真实 CAPTURE 节奏）
- 红线：预热后 30 帧 mean/P95 ≤ 200ms；六色生产 ColorDetector 全命中

## 默认档裁决表（候选 = performance/balanced/quality；reference 只记录永不默认）

| 档位 | 平均 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 红线 | 候选资格 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| performance | 49.7 | 49.0 | 53.9 | 47.6 | 60.8 | 通过 | 通过 | 通过（候选） |
| balanced | 61.6 | 61.4 | 67.8 | 55.9 | 72.3 | 通过 | 通过 | 通过（候选） |
| quality | 86.2 | 84.6 | 97.2 | 80.2 | 100.6 | 通过 | 通过 | 通过（候选） |
| reference | 177.6 | 174.8 | 199.0 | 168.3 | 205.8 | 通过 | 通过 | 只记录（永不默认） |

> 三闸裁决（#926）：候选须同时过 **自动业务契约**（pytest `optix_gpu` 组，
> tests/simulator/render/optix/test_optix_gpu.py）、**红线**（本表）与**人工拟真**
> （与真机反伽马参照图并排，#743 纯人工裁决，结果回写 issue #926）。三闸齐过才把
> 缺省 backend 切 `auto`；多档通过时优先人工观感最佳且 P95 留余量者，不只选最快档。

## 分段记录（红线外）

- `performance`：首次启动（构造）193ms；prepare 56ms；首个业务帧 48.1ms；IAS 更新 GPU 均值 0.634ms
- `balanced`：首次启动（构造）139ms；prepare 74ms；首个业务帧 65.0ms；IAS 更新 GPU 均值 0.711ms
- `quality`：首次启动（构造）136ms；prepare 106ms；首个业务帧 95.9ms；IAS 更新 GPU 均值 0.702ms
- `reference`：首次启动（构造）155ms；prepare 175ms；首个业务帧 205.8ms；IAS 更新 GPU 均值 0.733ms

## 六色检测计数

- `performance`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `balanced`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `quality`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `reference`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
