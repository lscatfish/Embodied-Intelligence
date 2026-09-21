# 2026-09-21 e2e B 层 runtime_config 根解析修复（#1876）

## 背景

三个修复 PR（#1873/#1874/#1875）合入 final 后做合并后验证：本地 final 快进更新、清理全部 worktree 与已合并分支，在主仓库根目录跑 `uv run pytest tests/embodied_agent/e2e/`。结果 21 通过、8 跳过——跳过的正是依赖 `runtime_config/` 本地资产的 B 层测试（test_bj1_calibration_replay 1 + test_bj1_layout_rig 2 + test_task2_parsed_flow 5），而 `runtime_config/` 实际存在。

## 根因

`tests/embodied_agent/e2e/test_bj1_layout_rig.py` 的 `default_runtime_config_root()`（#1850 引入）：

- 以 `cwd=测试文件目录` 执行 `git rev-parse --git-common-dir`，主仓库下 git 返回相对该目录的 `../../../.git`；
- 但 `Path(stdout).resolve()` 按 pytest 进程 CWD（仓库根）解析 → 得到 `D:\.git` → runtime_config 误判缺失 → B 层整组 skip；
- worktree 下 `--git-common-dir` 返回绝对路径恰好绕过此 bug——此前在 worktree 里验证通过（#1875 的 18 个 render_gpu 通过）掩盖了主仓库路径，同一批测试换个目录运行就静默降级为 skip。

## 修复

git 输出以子进程 CWD 为基准 resolve（`(cwd / stdout).resolve()`，绝对路径拼接天然归一），单行改动，#1850 单一实现处修一次（test_task2_parsed_flow 为薄包装复用）。

## 测试结果

- `uv run python` 直接调用解析函数：主仓库根目录运行命中 `D:\code\Embodied-Intelligence\runtime_config` ✓
- `uv run pytest tests/embodied_agent/e2e/`：29 全跑 0 跳过，全通过（见 PR）
- 快速套件（颜色仲裁/检出服务/颜色入库 API/标定 API）72 通过

## 遗留

无。
