# 2026-08-28：《yaw 动画最短时长合同修正（#953）》

## 背景

#948 修复后的 simulator 全量回归中，`test_duration_floor_and_speed` 在 xdist 并行
负载下偶发早于最短时长下限返回（`d5 = 0.13805 < 0.14`，期望 5° 命中最短时长
0.15s）；单独重跑通过。issue #953 定位为并行负载下的时序脆弱测试，要求修复时
不得简单放宽/删除时长断言。

## 根因

核对 `src/simulator/web/yaw_animator.py` 与 spec #561（User Story 2 / Implementation
Decisions：单次动画最短 150ms、5°→150ms）后发现：**不是纯调度噪声，是结构缺
口**。旋转循环对小步「首步立即施加、后续每步等 1 个 step_wall」：

- 5°：steps = ceil(0.15×30) = 5，step_wall = 0.03s，实际只等了 4×0.03 = 0.12s
- 名义总时长 0.15s 里，首步少算了 1 个 step_wall（0.03s），结构上比合同短

此前测试用 `d5 >= 0.14`（留 10ms 容差）掩盖了结构短 0.03s 的事实；并行负载下
调度噪声剥掉拖延后实测掉到 0.138s 触线。所以 "简单放宽到 0.13" 等于永久认掉
实现提前 2ms 的回归。

## 修复

**实现（`yaw_animator.py`）**：`rotate` 循环把「首步免等」改为「每小步（含首
步）先等 step_wall 再施加」——名义总等待 = steps × step_wall = duration 精确，
最短时长下限兑现为总墙钟合同（5°→0.15s、45°→0.5s）。打断/让位语义不变：等待
仍用 stop_event + wait_for，任一小步等待点可被新请求立即唤醒，代际让位逻辑未
动。接口（构造参数/返回语义/校验路径）零变化。

**测试（`test_yaw_animator.py::test_duration_floor_and_speed`）**：断言从容差下
限收紧为名义值（`d45 >= 0.5`、`d5 >= 0.15`），注释说明结构保证——每小步先等
后施加使名义总时长精确等于 duration，墙钟测量只可能因调度拖延更长，不可能早
于下限；若未来有人把「首步免等」改回去，断言会确定性复现失败（验收 #953 第
二条：仍能检测提前结束的真实回归）。

## 测试结果

- `tests/simulator/test_yaw_animator.py`：11 passed（含收紧后的
  `test_duration_floor_and_speed`：`d45 >= 0.5`、`d5 >= 0.15`）
- 该用例单测连续 3 次：全部通过（xdist 并行默认开启，即 issue 报告的负载场景）
- `tests/simulator/` 全量：380 passed、10 skipped、1 error
  （error 为 `render/optix/test_params.py` 无法导入 `simulator_optix`——见备注 2）

## 备注

1. **本地 tag `issue948` 阻断全仓库构建**：仓库存在本地注解 tag `issue948`（未
   推送，指向 #948 fix commit），hatchling vcs 版本源在任何 checkout 都无法从
   它解析版本，`uv run` 构建直接报错；已本地删除 `git tag -d issue948`（未推
   送、可重建），构建恢复。
2. **`simulator_optix` 为环境补齐项（非代码回归）**：这是 pybind11 构建的 OptiX
   原生模块（gitignore 的 `native/simulator_optix/` 工程，sim worktree 的 venv
   中已有构建，新 worktree 未装）。本次 953 修复面（yaw 动画时长合同）不经过
   该模块，`tests/simulator/` 全量除该 import error 外全部通过；该模块的构建
   安装属开发环境准备步骤（CI 亦如此），不在本 PR 范围内。