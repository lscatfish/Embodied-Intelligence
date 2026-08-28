# OptiX P0 实测结果

- 系统：Windows-11-10.0.26200-SP0
- Python：3.13.7
- 构建链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86
- GPU/驱动：RTX 5060 Laptop，驱动 592.01，sm_120
- SDK：OptiX 9.1.0，NVIDIA Image Scaling v1.0.3
- VS 2026 超出 CUDA 12.9 声明支持范围，构建显式使用 nvcc `-allow-unsupported-compiler`
- 正式门槛：平均值 <=200ms、P95 <=200ms、六色检测通过

| 档位 | 平均值 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 结论 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| direct | 186.474 | 182.437 | 213.352 | 164.257 | 239.851 | 通过 | 失败 |
| nis_2x | 51.033 | 50.310 | 61.156 | 46.627 | 64.088 | 通过 | 通过 |
| nis_1_5x_8spp | 64.780 | 64.065 | 72.813 | 57.876 | 76.594 | 通过 | 通过 |
| nis_1_5x_16spp | 82.007 | 79.244 | 94.584 | 77.344 | 100.743 | 通过 | 通过 |

## 分段均值

- `direct`：denoise=75.568ms, native_wall=182.791ms, nis_or_rgb=0.349ms, params_upload=0.094ms, readback=2.137ms, render=101.487ms, tone_map=0.602ms
- `nis_2x`：denoise=17.080ms, native_wall=47.478ms, nis_or_rgb=1.303ms, params_upload=0.079ms, readback=2.114ms, render=24.194ms, tone_map=0.115ms
- `nis_1_5x_8spp`：denoise=31.721ms, native_wall=61.179ms, nis_or_rgb=1.423ms, params_upload=0.094ms, readback=2.129ms, render=22.981ms, tone_map=0.258ms
- `nis_1_5x_16spp`：denoise=29.809ms, native_wall=78.529ms, nis_or_rgb=1.362ms, params_upload=0.056ms, readback=2.048ms, render=42.490ms, tone_map=0.239ms

## 冷启动与 IAS 诊断

- `direct`：冷启动 214.022ms；首次 launch/预热 181.020ms；IAS 更新均值 0.161ms；诊断组端到端均值 170.790ms
- `nis_2x`：冷启动 134.249ms；首次 launch/预热 49.060ms；IAS 更新均值 0.113ms；诊断组端到端均值 48.496ms
- `nis_1_5x_8spp`：冷启动 135.212ms；首次 launch/预热 62.161ms；IAS 更新均值 0.143ms；诊断组端到端均值 64.966ms
- `nis_1_5x_16spp`：冷启动 139.374ms；首次 launch/预热 74.393ms；IAS 更新均值 0.147ms；诊断组端到端均值 83.807ms

## 六色检测

- `direct`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `nis_2x`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `nis_1_5x_8spp`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
- `nis_1_5x_16spp`：{'RED': 1, 'ORANGE': 1, 'YELLOW': 1, 'GREEN': 1, 'BLUE': 1, 'PURPLE': 1}
