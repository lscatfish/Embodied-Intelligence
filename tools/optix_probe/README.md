# OptiX P0 探针

创建时间：2026-08-26

贡献人：Embodied-Intelligence Contributors

## 目标

本工具对应 issue #914，只验证 RTX 5060 Laptop 上的 OptiX 离屏出图性能、原生 wheel 构建链和六色最低正确性闸。它不属于生产 `src/`，也不接入 simulator 组合根。

固定链路：路径追踪 -> OptiXDenoiser -> Neutral tone mapping -> NVIDIA Image Scaling -> 主机 RGB 像素。

## 构建

先设置本机 SDK 环境变量，不在工程中写死安装位置：

```powershell
$env:OPTIX_ROOT = "<OptiX SDK 根目录>"
$env:CUDA_PATH = "<CUDA Toolkit 根目录>"
```

`OPTIX_ROOT` 必须包含 `include/optix.h`，`CUDA_PATH` 必须包含 `bin/cudart64_12.dll`。所有原生构建命令必须在仓库根执行，并通过 `vsdev` 进入 MSVC 开发环境：

```powershell
vsdev uv build --project tools/optix_probe --wheel
```

`pyproject.toml` 已把 CMake 生成器固定为 Ninja；如不使用环境变量，也可在构建参数中传 `-DOPTIX_ROOT=<OptiX SDK 根目录>`。

## 运行

```powershell
vsdev uv run --with tools/optix_probe/dist/embodied_optix_probe-0.1.0-cp313-cp313-win_amd64.whl `
  python -m optix_probe.benchmark --output tools/optix_probe/results
```

该命令必须从仓库根执行，使 benchmark 复用根项目环境中的生产 `ColorDetector`；wheel 本身不把仓库根项目伪装成公开包依赖。

输出包含环境版本、冷启动分段、四档稳态统计、IAS 诊断、六色检测结果和每档 PNG。

## 第三方代码

`third_party/nis/` 来自 NVIDIA GameWorks `NVIDIAImageScaling` v1.0.3（commit `35e13ba316c98eeecf16f37eae70ce88019911f6`），MIT 许可；本探针的 CUDA 后处理使用其配置结构和官方 64 相位 6-tap scaler 系数，锐化参数固定为 0。
