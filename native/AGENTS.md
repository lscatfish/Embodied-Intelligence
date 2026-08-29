# native/ AGENTS.md

OptiX/CUDA 生产渲染 sidecar wheel 集合（#924 / ADR 0025）：独立于主 Hatch wheel
的可选原生扩展，隔离 CUDA/OptiX 构建链——无 GPU 环境安装主包照常走 WebGL，
不触碰本目录的构建。

## 包清单

| 包 | 作用 |
| --- | --- |
| `simulator_optix/` | `embodied-simulator-optix` 发行版（import `simulator_optix`，扩展 `simulator_optix._native`）：OptiX sm_120 渲染内核——路径追踪（4 反弹；#959 起 glTF metallic-roughness PBR + 面积光 NEE×BSDF MIS + depth≥2 RR）→ OptiXDenoiser → Neutral tone mapping（#908）→ NIS/直出 BGR；Python 门面 `NativeRenderer`/`probe_runtime()`/`get_profile()`/`materials_patchable()` + `desc` 值对象（`StaticSceneDesc`/`FrameDesc`/`TextureDesc`，#955 纹理；`MaterialDesc` 带 PBR 四参数，缺省 (0,1,0,0) = Lambertian 精确退化组）；任务卡 UV/CUDA 纹理采样 + 指纹增量热更新（#955：`update_textures` 只传变化槽，RGB8→uchar4 CUDA array→texture object→SBT patch，不重建 GAS/IAS）；材质参数热更新（#959：`update_materials` 逐 record patch SBT 数值字段、失败回滚，结构不兼容抛错由调用方走 prepare）；已接入 simulator 组合根（`src/simulator/render/optix/`，#925：OptixRenderer adapter + params 快照转换 + optix_available 探测，经 render/selection.py 启动期选择） |

## 铁律

- **认证范围（首期）**：仅 Windows + OptiX 9.1.0 + CUDA 12.9 + MSVC 19.50.x + sm_120。CMake 强制：Ninja 唯一生成器、`CUDAToolkit 12.9 EXACT`、`OptiX 9.1 EXACT`、MSVC 高于 19.5x 直接失败（不放宽 `-allow-unsupported-compiler` 到未验证版本）、`compute_120` PTX。
- **版本随仓库 Git/VCS**（setuptools-scm，root 指仓库根），不维护独立版本号。
- **不提交 wheel、CUDA DLL、OptiX SDK 文件**；CUDA runtime 静态链接，运行期只依赖 NVIDIA 驱动（`nvcuda.dll` + 驱动自带 `optix.64.dll`），导入不读 `CUDA_PATH`。
- **native 零文件 I/O、零 Python 回调**：场景/光照/相机全部由 Python `desc` 值对象推入；pybind 边界不公开内部 struct。
- **主包接入方式**：根 `pyproject.toml` 可选 extra `optix` + `[tool.uv.sources]` 路径源；普通 extras 不触发 native 构建；`src/` 只允许运行期探测 import（PR-C 的 `render/optix/available.py`），不静态依赖。
- **测量与证据**：六色/200ms 正式测量走 `tools/optix_probe/benchmark.py`（#926 起直驱生产 RenderSnapshot fixture，输出 `results_pr_d/`；历史证据 `results/`、`results_production/` 原样保留）。
- **PR-D 双闸裁决（#926，RTX 5060 Laptop/sm_120/驱动 592.01）**：共享契约（tests/simulator/render/contract.py）三后端全绿；红线三档全过（performance 49.7/53.9、balanced 61.6/67.8、quality 86.2/97.2 ms mean/P95）；人工拟真闸因 adapter 缺任务卡内容（功能级）/steel/paper 纹理/PBR 光泽不过（缺陷 #947）——**缺省 backend 保持 webgl，OptiX 显式 opt-in**；纹理/光泽进 native 的施工方向见 #947。

## 构建（原生验证闸，需 vsdev 环境）

```bash
# 1. 构建 wheel（不设 OPTIX_ROOT 时经卸载注册表自动发现标准安装的 SDK）
vsdev uv build --project native/simulator_optix --wheel

# 2. 装轮跑测试（含原生闸：无 wheel 的环境自动 skip）
uv run --with ./native/simulator_optix/dist/*.whl pytest native/simulator_optix/tests -v

# 3. 四档正式测量（#961 统一口径：四档全门控 mean ≤200ms / P95 ≤220ms）
vsdev uv run --extra optix python tools/optix_probe/benchmark.py
```

普通 CI 不构建本目录；相关 PR 必须通过上述原生验证闸。

## 档位（唯一事实源 `python/simulator_optix/profiles.py`）

| 档位 | 渲染分辨率 | spp | 后处理 | 输出 |
| --- | --- | --- | --- | --- |
| performance | 1536×1024 | 16 | 降噪 + NIS x2 | 3072×2048 BGR |
| balanced | 2048×1365 | 8 | 降噪 + NIS x1.5 | 3072×2048 BGR |
| quality | 2048×1365 | 16 | 降噪 + NIS x1.5 | 3072×2048 BGR |
| full_resolution | 3072×2048 | 2 | 降噪，全分辨率直出（无 NIS） | 3072×2048 BGR |

`full_resolution` 是 auto 首选默认档（#961；旧名 `reference` 已删除不保留别名）。

## 目录地图

```
native/simulator_optix/
  pyproject.toml          # scikit-build-core + setuptools-scm（VCS 版本）
  CMakeLists.txt          # Ninja/CUDA 12.9/OptiX 9.1/MSVC 闸 + PTX 嵌入 + _native
  cmake/FindOptiX.cmake   # SDK 发现：cache/env OPTIX_ROOT → 注册表 → find_path
  cmake/embed_ptx.cmake   # PTX → C++ 头（符号参数化）
  cpp/bindings.cpp        # pybind 边界（GIL 释放、纯 Python 数据进、BGR ndarray 出）
  cpp/renderer.{h,cpp}    # NativeRenderer + probe_runtime（GAS/IAS/SBT/pipeline/降噪）
  cuda/device_programs.cu # 路径追踪设备程序（FrameParams 逐帧参数）
  cuda/postprocess.{cu,h} # Neutral tone mapping + NIS + BGR 输出
  include/shared.h        # 主机/设备共享契约
  python/simulator_optix/ # 门面：__init__（NativeRenderer/probe_runtime）+ profiles + desc
  third_party/nis/        # NVIDIA Image Scaling v1.0.3（MIT，许可见 docs/THIRD_PARTY_LICENSES.md）
  tests/                  # profiles/desc 无 GPU 可测；test_native_gate 需 wheel
```
