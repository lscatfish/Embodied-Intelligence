# pytest 内存峰值治理与 GPU 跨会话互斥（#1180）

## 背景

两个用户报告：①每次启动 pytest「占用 20G 空间」；②两个子代理并发跑独立 pytest 时 GPU 模块（慢者）必挂，单跑不挂。

## 排查结论（实测，RTX 5060 Laptop / 16GB RAM / Windows）

- **「20G」是内存提交量不是磁盘**：全量运行期间 C/D 磁盘剩余恒定，commit 从基线 17.7G 冲到 42.5G（+~25G）。来源：`-n auto` 16 个 xdist worker 各自独立加载重依赖（cv2/mujoco/onnxruntime 等）+ headless Edge 峰值 2G + 测试子进程；34 个 python 进程 = uv trampoline + 真解释器成对 ×16 + 控制器（trampoline 本身极轻）。
- **双会话 GPU 挂的根因**：`xdist_group("render_gpu")` 只在单 pytest 会话内串行；两个会话（各自 worktree）的 GPU 串行链同时压同一块独显（OptiX 进程内 CUDA 上下文 ×2），帧率腰斩 → `test_optix_perf_matrix` / `test_full_resolution_*` 性能红线（mean ≤200/P95 ≤220ms）断言失败。复现：并发两会话双方 3 个 OptiX 测试挂，P95=363ms；单跑全绿。

## 改动（分支 fix/pytest-worker-mem-gpu-lock，基于 building）

1. `tests/conftest.py`：`_XDIST_MAX_WORKERS` 16 → 8（实测依据写进注释）。
2. `tests/conftest.py`：新增机器级 GPU 锁 `render_gpu_machine_lock`——autouse + `xdist_group` 守卫 + module 级粒度；锁路径 `%TEMP%/embodied-intel-render-gpu.lock`（机器固定，per-worktree `.pytest_cache` 跨树互不可见不可用）；`_lm_studio_lock` 改名通用 `_file_lock` 供两锁共用（同一功能禁止重复实现）。
   - **两轮实现教训**：第一轮用 `pytest_collection_modifyitems` + `add_marker(usefixtures)` 挂载——完全无效（Function 创建时 fixture 闭包 `_fixtureinfo` 已定型，晚加的 marker 进不了闭包，锁文件从未创建）；且 function 级锁罩不住 module 级 GPU 资源 fixture（`optix_capture` 的 prepare 在锁外，PTX 编译正是争抢大头）。正确形态：autouse（同 scope 先于参数 fixture 实例化，`--setup-show` 验证 SETUP M render_gpu_machine_lock → SETUP M optix_capture）。
3. `tests/embodied_agent/infra/test_lm_studio_lock.py`：跟随改名；新增 GPU 锁 fixture 持锁/直通两测。
4. `pyproject.toml` 注释、`tests/AGENTS.md`「GPU 并发串行化」条目同步。

## 测试结果

- ruff format/check 通过；infra 单测 40 passed。
- 全量（8 worker + 锁）：**2186 passed / 21 skipped / 0 failed，4:28**（16 worker 时 5:25——少了换页反而更快）；峰值 commit **29.7G（↓13G）**，python 进程 18（原 34）。
- 双会话并发 GPU 范围（锁生效）：P95 从 363ms → 228ms，两会话从各挂 3 个 → 各挂 ≤1 个；剩余失败为 GPU 功耗钳制态的独立边缘性（见下）。
- 锁机制验证：`--setup-show` 确认闭包与实例化顺序；持锁/直通单测；filelock 释放即删锁文件（无 stale）。

## 双轴评审整改（PR #1182）

评审结论 1 P1 + 2 P2 + 3 P3，全部整改：

- **P1（覆盖缺口）**：module 级守卫在 Module 节点上取不到 function 级 `xdist_group` 标记，`test_mount_config.py` 面板帧预览（函数级标记、混合模块 59 测仅 1 GPU）静默逃逸机器锁。整改为**互补双粒度**：收集期在 `config.stash` 登记纯 GPU 模块路径集（模块内全部条目属 render_gpu 组）；`_render_gpu_module_lock`（module 级 autouse）对纯模块整模块持锁（罩住模块级 GPU 资源 fixture），`_render_gpu_item_lock`（function 级 autouse）对混合模块的 render_gpu 条目按测试持锁（该条目资源函数内自持）。守卫互补不嵌套（同路径两把 FileLock 实例同进程互卡）。接线验证：optix `SETUP M _render_gpu_module_lock` 先于 `SETUP M optix_capture`；mount_config 该条目出现 `SETUP F _render_gpu_item_lock` 且通过。
- **P2**：worker 上限注释「全量耗时 5.5→约 7 分钟」为被证伪的预测值，改实测（8 worker 全量 4:28 反快于 16 worker 的 5:25，峰值 29.7G）；`tests/embodied_agent/infra/AGENTS.md` 词条补 render_gpu 锁测试登记。
- **P3**：测试文件补私有名访问豁免标注；锁 docstring 等待上界改为「以模块时长为界（render_gpu 模块实测均 <220s），filelock 默认无限等待与 LM Studio 锁同款」。

整改后：infra 42 passed；全量 **2188 passed / 21 skipped / 0 failed，4:07**。

## 遗留

- **#1181（新开）**：`test_optix_perf_matrix` 在 GPU 功耗钳制（~40W，AC + 平衡计划，温度正常）状态下边缘性失败——新旧代码同样受影响、与并发无关（单进程隔离跑通过、同机同范围无锁 building 原样代码也挂）。候选方向：排查本机 GPU 功耗策略；断言敏感度问题需单独评审。
- 双会话并发全量仍有内存压力（2 × ~30G > 46.5G 提交上限的理论估算），建议第二个会话用 `--testmon` 或 `-m "not webgl_gpu and not optix_gpu"`；未做会话间内存协调。
