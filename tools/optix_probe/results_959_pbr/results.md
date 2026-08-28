# OptiX 默认档裁决测量（PR-D / #926）

- 系统：Windows-11-10.0.26200-SP0；Python：3.13.7
- GPU/驱动：NVIDIA GeForce RTX 5060 Laptop GPU（sm_120，驱动 592.01）
- 认证工具链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86，OptiX SDK 9.1.0，NIS v1.0.3
- 测量入口：Python `SceneRenderer.render()`（快照→desc 转换 + native 路径追踪/NIS → BGR host buffer）；
  JPEG/TCP 不计；快照组装在计时外；帧间微移 ±1mm 触发逐帧 IAS 更新（对拍真实 CAPTURE 节奏）
- 红线（#961 统一口径）：预热后 30 帧 mean ≤ 200ms / P95 ≤ 220ms；六色生产 ColorDetector 全命中

## 默认档裁决表（四档全门控；full_resolution = auto 首选默认档，#961）

| 档位 | 平均 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 红线 | 判定 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| performance | 92.0 | 85.1 | 129.6 | 77.5 | 142.2 | 通过 | 通过 | 通过 |
| balanced | 108.4 | 98.9 | 146.6 | 91.0 | 184.2 | 通过 | 通过 | 通过 |
| quality | 157.8 | 152.4 | 205.3 | 132.3 | 223.8 | 通过 | 通过 | 通过 |
| full_resolution | 161.6 | 157.5 | 213.0 | 134.1 | 233.2 | 通过 | 通过 | 通过 |

> 三闸裁决（#926）：候选须同时过 **自动业务契约**（pytest `optix_gpu` 组，
> tests/simulator/render/optix/test_optix_gpu.py）、**红线**（本表）与**人工拟真**
> （与真机反伽马参照图并排，#743 纯人工裁决，结果回写 issue #926）。三闸齐过才把
> 缺省 backend 切 `auto`；多档通过时优先人工观感最佳且 P95 留余量者，不只选最快档。

## 分段记录（红线外）

- `performance`：首次启动（构造）252ms；prepare 95ms；首个业务帧 77.8ms；IAS 更新 GPU 均值 0.678ms
- `balanced`：首次启动（构造）156ms；prepare 87ms；首个业务帧 94.9ms；IAS 更新 GPU 均值 0.789ms
- `quality`：首次启动（构造）156ms；prepare 134ms；首个业务帧 190.8ms；IAS 更新 GPU 均值 0.758ms
- `full_resolution`：首次启动（构造）174ms；prepare 129ms；首个业务帧 148.7ms；IAS 更新 GPU 均值 0.699ms

## 六色检测计数

- `performance`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `balanced`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `quality`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `full_resolution`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
