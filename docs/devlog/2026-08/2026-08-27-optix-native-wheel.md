# 2026-08-27 #924 PR-B：OptiX sm_120 生产 native wheel 与原生验证闸

Part of #909（分级渲染后端）。前置 #923 已随 PR #928 合入 sim，本日随后施工。

## 交付内容

- **`native/simulator_optix/`（新顶层目录）**：`embodied-simulator-optix` 发行版
  （import `simulator_optix`，扩展 `simulator_optix._native`）——#914 P0 内核按生产
  接口重构的可独立构建/加载/prepare/render/close 的 native deep module：
  - `CMakeLists.txt`：Ninja 唯一生成器、`CUDAToolkit 12.9 EXACT`、`OptiX 9.1 EXACT`、
    MSVC 版本闸（19.5x 自动 `-allow-unsupported-compiler` + 警告；≥19.60 直接失败）、
    `compute_120` PTX 嵌入、CUDA runtime 静态链接（`CUDA::cudart_static`）。
  - `cmake/FindOptiX.cmake`（新）：SDK 发现顺序 cache/env `OPTIX_ROOT` → Windows 卸载
    注册表（DisplayVersion 匹配 + UninstallString 推根）→ `find_path`；显式路径无效
    直接失败不回退；版本以 `optix.h` 的 `OPTIX_VERSION` 宏为准。
  - C++/CUDA 重构：程序化场景删除（网格/材质/实例/相机/光全由 Python desc 推入）；
    GAS 按唯一网格构建缓存；SBT 材质记录来自 Python 目录（删 P0 硬编码 8 色）；
    IAS 无变化跳过/位姿变化 UPDATE/拓扑变化显式重建；输出 BGR（删 Python 全帧换
    通道）；close 幂等、close 后 prepare/render 明确报错；`probe_runtime()` 模块级
    结构化能力探测（driver/runtime/GPU 架构，sm_120 唯一认证）。
  - Python 门面：`profiles.py` 四档唯一事实源（performance/balanced/quality/reference，
    输出恒 3072×2048）、`desc.py` 静态场景/逐帧值对象（全部冻结 + 构造期校验，无
    wheel 可测；id→索引解析在 Python 侧暴露错误）、`__init__.py` 延迟 import
    `_native`（不读 CUDA_PATH、无 add_dll_directory）。
  - `third_party/nis/` 随迁（NVIDIA Image Scaling v1.0.3，MIT）。
- **根 `pyproject.toml`**：可选 extra `optix` + `[tool.uv.sources]` 路径源
  `native/simulator_optix`；普通 extras 不触发 native 构建；**删除运行时依赖
  `pybind11`**（只存在于 native `build-system.requires`）。
- **`tools/optix_probe/` 迁移**：删除 P0 的 native/CMake/pyproject/tests（已迁生产包），
  只保留 `benchmark.py`（改 import `simulator_optix`；保留 `_distribution`/
  `_mean_timings`/`_color_gate`/`_run_profile`/`run`；P0 12 实例场景 Python 复刻）、
  `results/`（P0 证据原样）与新输出目录 `results_production/`（本日四档正式测量证据）。
- **测试**：`native/simulator_optix/tests/`——profiles 四档精确锁、desc 参数校验
  （无 GPU 可测）、`test_native_gate.py`（需 wheel，无 wheel 自动 skip：probe 结构、
  environment 构建信息、四档 3072×2048 BGR、BGR 通道序、close 幂等/关闭后报错、
  prepare/close 循环、双实例逐位一致）。
- **文档**：`native/AGENTS.md`（新）；根 AGENTS.md 目录表加 `native/`；
  `src/AGENTS.md`、`src/simulator/AGENTS.md`、`tools/AGENTS.md`、`tools/README.md`、
  `docs/THIRD_PARTY_LICENSES.md`（NIS 路径随迁更新）同步。

## 原生验证闸结果（本机 RTX 5060 Laptop / 驱动 592.01 / CUDA 12.9 / OptiX 9.1.0）

- `vsdev uv build --project native/simulator_optix --wheel` 成功
  （`embodied_simulator_optix-0.9.1.dev24+g...`，版本随仓库 Git）。
- 不设 `OPTIX_ROOT` → 注册表自动发现 SDK 构建成功；显式错误路径
  `D:/nonexistent_optix` → 直接失败、信息准确（不回退）。
- 装轮 `pytest native/simulator_optix/tests`：32 passed。
- 四档 benchmark（30 正式帧 + 30 诊断帧，`results_production/`）：

  | 档位 | 平均 ms | P95 ms | 六色 |
  | --- | ---: | ---: | --- |
  | performance | 53.8 | 68.2 | 6/6 |
  | balanced | 67.1 | 74.8 | 6/6 |
  | quality | 93.6 | 104.5 | 6/6 |
  | reference（只记录） | 199.7 | 234.1 | 6/6 |

- wheel 导入无 `CUDA_PATH` 正常（静态 cudart）；IAS 更新均值 ~0.2ms（与 P0 一致）。
- `uv run ruff format/check`（native/ + benchmark.py）与
  `uv run pytest tests/simulator -m "not webgl_gpu"`（333 passed）全绿。

## 施工中抓到并修复的 bug

1. **UTF-8 中文注释 vs cl 代码页**：nvcc PTX 命令缺 `-Xcompiler=/utf-8`，cl 按
   GBK(936) 解析中文注释撕裂语法（C4819 → 结构体解析失败）；CMake 模块编译本有
   该旗标，只有自定义 PTX 命令漏了。
2. **CUDA 12.9 编译器探测先于版本闸**：`-allow-unsupported-compiler` 必须经
   `CMAKE_CUDA_FLAGS_INIT` 在 `project()` 前预置（P0 同法），事后
   add_compile_options 来不及。
3. **CMake POSIX 正则**：不支持 `(?i)`（改 TOLOWER）；`[^ \n]` 截断含空格的注册表
   键名（"OptiX SDK 9.1.0" → "OptiX"，放宽到 `[^\n]`）；值捕获先取行再匹配防跨行吞并。
4. **双实例 CUDA context 串扰**（原生闸测试抓到）：第二个渲染器创建后线程当前
   context 被抢占，第一个渲染器的事件/流跨 context 报 "invalid resource handle"；
   修复 = prepare/render/close 入口显式 `cuCtxSetCurrent` 归位（多实例纪律）。

## 遗留 / 下一步

- PR-C（#925）：OptixRenderer adapter + `probe_runtime` 能力探测 + 启动期后端选择
  （snapshot → `static_scene_desc`/`frame_desc` 转换消费本次交付的 desc 值对象）。
- PR-D（#926）：auto 缺省与完整语义对拍。
- scikit-build-core 的 `[[tool.dynamic-metadata]]` 在 1.0.x 需用 `field =`（非
  `name =`）键；已按此写，若未来升级语法变化需随迁。
