# OptiX 生产 wheel 实测结果（PR-B）

- 系统：Windows-11-10.0.26200-SP0
- Python：3.13.7
- 构建链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86
- GPU/驱动：NVIDIA GeForce RTX 5060 Laptop GPU，驱动 592.01，sm_120
- SDK：OptiX 9.1.0，NVIDIA Image Scaling v1.0.3
- VS 2026 超出 CUDA 12.9 声明支持范围，构建显式使用 nvcc `-allow-unsupported-compiler`
- 正式门槛（performance/balanced/quality）：平均值 <=200ms、P95 <=200ms、六色检测通过；reference 只记录

| 档位 | 平均值 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| performance | 53.773 | 50.998 | 68.171 | 49.483 | 81.996 | 通过 | 通过 |
| balanced | 67.058 | 66.631 | 74.848 | 61.406 | 78.561 | 通过 | 通过 |
| quality | 93.630 | 94.583 | 104.515 | 83.714 | 109.723 | 通过 | 通过 |
| reference | 199.653 | 194.719 | 234.130 | 176.888 | 238.003 | 通过 | 只记录 |

## 分段均值

- `performance`：denoise=18.630ms, native_wall=50.659ms, params_upload=0.123ms, readback=2.087ms, render=25.912ms, scale_or_bgr=1.351ms, tone_map=0.110ms
- `balanced`：denoise=33.749ms, native_wall=63.929ms, params_upload=0.111ms, readback=2.119ms, render=23.815ms, scale_or_bgr=1.495ms, tone_map=0.241ms
- `quality`：denoise=34.527ms, native_wall=90.311ms, params_upload=0.118ms, readback=2.256ms, render=49.104ms, scale_or_bgr=1.535ms, tone_map=0.247ms
- `reference`：denoise=82.972ms, native_wall=196.494ms, params_upload=0.115ms, readback=2.112ms, render=107.790ms, scale_or_bgr=0.347ms, tone_map=0.650ms

## 冷启动与 IAS 诊断

- `performance`：冷启动 208.477ms；首次 launch/预热 54.882ms；IAS 更新均值 0.171ms；诊断组端到端均值 55.850ms
- `balanced`：冷启动 136.694ms；首次 launch/预热 77.778ms；IAS 更新均值 0.153ms；诊断组端到端均值 66.792ms
- `quality`：冷启动 140.667ms；首次 launch/预热 100.814ms；IAS 更新均值 0.146ms；诊断组端到端均值 92.403ms
- `reference`：冷启动 148.758ms；首次 launch/预热 178.279ms；IAS 更新均值 0.192ms；诊断组端到端均值 192.882ms

## 六色检测

- `performance`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `balanced`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `quality`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `reference`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
