# 2026-08-26 OptiX P0 探针

## 功能变更

- 新增独立 `tools/optix_probe/` scikit-build-core 工程，通过 CMake 显式生成 Ninja 构建图。
- 使用 MSVC 19.50 编译 C++ host，nvcc 12.9 编译 `sm_120` CUDA/PTX，pybind11 生成 Python 3.13 wheel。
- 显式创建 CUDA context 后传入 OptiX 9.1，构建静态 GAS/IAS、SBT 和持久 pipeline。
- 实现相机与腕部光仅更新 launch parameters 的四反弹离屏路径追踪场景；代表负载含 6520 个实例化三角形（3212 个唯一 GAS 三角形）。
- 接入 OptiXDenoiser、Neutral tone mapping、sRGB OETF、NVIDIA Image Scaling v1.0.3 CUDA 语义移植和主机 RGB 回读。
- 新增四档正式测量、冷启动、IAS 更新诊断、PNG 样图和生产 `ColorDetector.detect_all` 六色闸。
- vendoring NIS v1.0.3 配置、系数与 MIT 许可，并同步第三方许可清单。
- OptiX/CUDA 安装位置全部由 `OPTIX_ROOT`/`CUDA_PATH` 或 CMake 参数提供，源码不含机器绝对路径。

## 测试结果

- wheel 构建：通过。scikit-build-core 1.0.3、CMake 4.1.0-rc4、Ninja 1.12.1、MSVC 19.50.35730、CUDA 12.9.86、OptiX 9.1.0、`sm_120`。
- 正式矩阵：四档均完成预热 3 帧、常态 30 帧、IAS 诊断 30 帧。
- 3072x2048 直出 16 spp：平均 186.474ms、P95 213.352ms，性能闸失败，六色通过。
- 1536x1024 16 spp + NIS x2：平均 51.033ms、P95 61.156ms，性能与六色通过。
- 2048x1365 8 spp + NIS x1.5：平均 64.780ms、P95 72.813ms，性能与六色通过。
- 2048x1365 16 spp + NIS x1.5：平均 82.007ms、P95 94.584ms，性能与六色通过。
- 冷启动均低于 215ms；首次 launch/预热均低于 182ms；IAS 更新均值 0.11~0.15ms；全部样图人眼检查无黑帧、错色、明显 halo 或断边。

## 遗留问题

- CUDA 12.9 尚未声明支持 VS 2026，探针必须使用 nvcc `-allow-unsupported-compiler`；生产化前需确定受支持工具链或升级 CUDA。
- P0 仅使用程序化最小场景，完整 `panel_view`、材质、畸变与 WebGL/OptiX 语义对拍仍属于 #909 PR-B/PR-C。
- 三个超分档仅为性能候选，生产默认档由后续画质验收决定。
- 全量 pytest 首轮为 2032 passed、21 skipped、1 个 WebGL GPU 联动超时；该唯一失败用例单独复跑 11.56s 通过，未修改生产代码或降低断言。
