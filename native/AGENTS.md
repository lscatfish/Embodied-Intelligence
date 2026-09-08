# native/ AGENTS.md

OptiX/CUDA 生产渲染 sidecar wheel 集合（ADR 0025）：独立于主 Hatch wheel
的可选原生扩展，隔离 CUDA/OptiX 构建链——无 GPU/未装 wheel 的环境经 auto
候选链降级照常走 WebGL，不触碰本目录的构建。

## 包清单

| 包 | 作用 |
| --- | --- |
| `simulator_optix/` | `embodied-simulator-optix` 发行版（import `simulator_optix`，扩展 `simulator_optix._native`）：OptiX sm_120 渲染内核——路径追踪（4 反弹；glTF metallic-roughness PBR + 面积光 NEE×BSDF MIS + depth≥2 RR）→ OptiXDenoiser → Neutral tone mapping（与 WebGL/JS tone_map_math 同一曲线；#1414 曝光增益 exposure 参数在 Neutral 曲线前乘，与 JS 同语义，1.0 恒等）→ NIS/直出 BGR（#1419 出图颗粒 grain 参数在两个最终内核内、输出分辨率、量化前应用——sRGB 解码回线性域加噪再编码，与 WebGL finish.js 同语义同点，0.0 = 关闭像素级直通）；Python 门面 `NativeRenderer`（`prepare`/`update_textures`/`update_materials`/`render_frame`）+ `probe_runtime()`/`get_profile()`/`materials_patchable()` + desc 值对象（`StaticSceneDesc`/`FrameDesc`/`TextureDesc`/`MaterialDesc`；PBR 四参数 metalness/roughness/clearcoat/clearcoat_roughness，缺省 (0,1,0,0) = Lambertian 精确退化组；FrameDesc.exposure/grain 默认 1.0/0.0 只做结构校验（有限正数/有限非负），量程政策归 src 侧 `mount.validate_exposure`/`mount.validate_grain`）；`update_textures` 只传变化槽（RGB8→uchar4 CUDA array→texture object→SBT patch，不重建 GAS/IAS）；`update_materials` 逐 record patch SBT 数值字段、失败回滚，结构不兼容抛错由调用方重新 prepare；已接入 simulator 组合根（`src/simulator/render/optix/`：OptixRenderer adapter + params 快照转换 + `optix_available` 探测，经 `render/selection.py` 启动期选择） |

## 铁律

- **认证范围**：仅 Windows + OptiX 9.1.0 + CUDA 12.9 + MSVC 19.50.x + sm_120。CMake 强制：Ninja 唯一生成器、`CUDAToolkit 12.9 EXACT`、`OptiX 9.1 EXACT`、MSVC ≥19.60 直接失败（19.50.x 项目实测可用，自动附加 `-allow-unsupported-compiler`，不放宽到未验证版本）、`compute_120` PTX。
- **版本随仓库 Git/VCS**（setuptools-scm，root 指仓库根），不维护独立版本号。
- **不提交 wheel、CUDA DLL、OptiX SDK 文件**；CUDA runtime 静态链接，运行期只依赖 NVIDIA 驱动（`nvcuda.dll` + 驱动自带 `optix.64.dll`），导入不读 `CUDA_PATH`。
- **native 零文件 I/O、零 Python 回调**：场景/光照/相机全部由 Python `desc` 值对象推入；pybind 边界不公开内部 struct。
- **主包接入方式**：根 `pyproject.toml` 可选 extra `optix` + `[tool.uv.sources]` 路径源 `embodied-simulator-optix = { path = "native/simulator_optix" }`；普通 extras 不触发 native 构建；`src/` 只允许运行期探测 import（`render/optix/available.py`），不静态依赖。
- **uv 构建缓存键**：`simulator_optix/pyproject.toml` 的 `[tool.uv] cache-keys`（构建输入 ctime + git commit/tags）让 commit 前进时正确重建 wheel（默认 mtime 启发式会静默装旧 commit 版本，#1193；真 clone 与 worktree 均实测，worktree 需 uv ≥0.11.20，早期版本受 [#19705](https://github.com/astral-sh/uv/issues/19705) 影响读 null）；跨 worktree 不复用已编 wheel（uv file 键为 ctime 非内容哈希，每棵新树仍需构建一次）。新增构建输入目录须同步补键（cache-keys 整体替换默认键），`build/`/`dist/` 不参与判定。
- **测量与证据**：六色/正式测量走 `tools/optix_probe/benchmark.py`（直驱生产 RenderSnapshot fixture，与共享契约 `tests/simulator/render/contract.py` 同款摆位；输出 `results_pr_d/` 下 results.json + results.md，样图不入库）；红线 mean ≤200ms / P95 ≤220ms（JPEG/TCP 另计）。
- **后端缺省与选择**：`render.backend` 缺省 `auto`（候选链：engine=pathtrace → OptiX → WebGL pathtrace → WebGL raster，全部 unavailable 才报错）；backend 选择只发生在启动期，运行期无切换通道（OptiX 档位内热切归 `render/optix/profile_service.py`）；改 backend/engine/profile 改 `simulator.yaml` 重启生效；probe 判可用之后的构造/prepare 失败 = 后端故障，原样抛出不尝试下一档。

## 构建（原生验证闸，需 vsdev 环境）

```bash
# 1. 构建 wheel（不设 OPTIX_ROOT 时经卸载注册表自动发现标准安装的 SDK）
vsdev uv build --project native/simulator_optix --wheel

# 2. 装轮跑测试（含原生闸：无 wheel 的环境自动 skip）
uv run --with ./native/simulator_optix/dist/*.whl pytest native/simulator_optix/tests -v

# 3. 四档正式测量（红线 mean ≤200ms / P95 ≤220ms）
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

`full_resolution` 是 auto 首选默认档；档名无别名（未知名 ValueError）。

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
  cuda/postprocess.{cu,h} # Neutral tone mapping（#1414 exposure 参数：Neutral 曲线前乘，1.0 恒等）+ NIS + BGR 输出（#1419 grain 参数：最终内核输出分辨率 tone map 后线性域加噪，0.0 直通）
  include/shared.h        # 主机/设备共享契约
  python/simulator_optix/ # 门面：__init__（NativeRenderer/probe_runtime）+ profiles + desc
  third_party/nis/        # NVIDIA Image Scaling v1.0.3（MIT，许可见 docs/THIRD_PARTY_LICENSES.md）
  LICENSE                 # Apache-2.0 全文（wheel 分发，进 .dist-info/licenses/）
  NOTICE                  # 版权与许可指引（wheel 分发）
  THIRD_PARTY_LICENSES.txt# wheel 内第三方声明：NIS MIT 全文 + OptiX/CUDA 使用声明
  tests/                  # profiles/desc 无 GPU 可测；test_native_gate 需 wheel
```

> wheel 分发合规：`pyproject.toml` 的 `[tool.scikit-build] wheel.license-files` 把
> LICENSE/NOTICE/THIRD_PARTY_LICENSES.txt 打进 `.dist-info/licenses/`；改这三个文件
> 或新增分发组件时，同步更新 `THIRD_PARTY_LICENSES.txt` 与 `docs/THIRD_PARTY_LICENSES.md`（§3.5）。
