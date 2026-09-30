# 2026-09-30 task2_verify 自包含化（runtime/材质档案随库 fixtures）

## 变更点

- 新增随库 fixture：`tools/task2_verify/fixtures/runtime/`（86K：waypoints/观测站位/相机模型/颜色档案，仿真 z 平移口径，来源 `data/sim_runtime_0927`，排除 144M 补偿经验大头）与 `fixtures/sim_profiles/`（active.txt + default.yaml，来源 `data/sim_profiles`）
- `harness.py::default_runtime_config_root()`：定位链 `EMBODIED_RUNTIME_CONFIG` → git 根 runtime_config 改为 `EMBODIED_RUNTIME_CONFIG` → **fixtures/runtime（默认随库）**；删除 git rev-parse 回退与 `import subprocess`
- `linked_rig_testkit.py`：`ProfileStore(PROFILE_DIR_DEFAULT)`（= data/sim_profiles 本地资产）→ `ProfileStore(SIM_PROFILES_FIXTURE_ROOT)`（随库 fixtures），新增常量单一定义处（与 BJ1_LAYOUT_FIXTURE_ROOT 同模式）
- 文档同步：main.py 模块 docstring 与报错文案、README.md 依赖段/不进 CI 段（顺手把 9-30 重基线漏改的 bj1 字样更正为 bj2）、两处 docstring 的 data/sim_runtime_0927 提法

## 效果

clone 后 `uv run python tools/task2_verify/main.py` 不再依赖任何 gitignored 本地资产（点位/相机模型/颜色档案/材质档案/布局全部随库）；想跑实机口径仍可 `EMBODIED_RUNTIME_CONFIG=<本地 runtime_config>` 覆盖。CI 仍不可跑（GPU 出图环境缺失，与本地资产无关）。

## 验证

- ruff check/format 全过
- 功能自检：`default_runtime_config_root()` → fixtures/runtime；`_real_fov_deg` 48.30°（camera_model.json 有效）；`ProfileStore(SIM_PROFILES_FIXTURE_ROOT).load_active()` 材质 2 项
- `main.py --list` 冒烟：19 场景清单正常输出（import 链完整）
- tests/ 对 task2_verify 仅注释提及、零代码引用，无需改测试

## 遗留

全场景实跑（playwright + 独显 GPU）未在本轮执行——fixtures 内容与原 data/ 源逐字节一致（cp 拷贝），加载路径已验证；下次全量验证时顺带确认。
