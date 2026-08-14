# 2026-08-14 issue #386：mod-90 折叠与 4θ 圆平均单点化

## 背景

#369 sub-issue ②（前置 #385 已合并入集成分支）。把 mod-90 折叠与 4θ 圆平均
各自统一为 `robot/pose.py` 的唯一实现，消除 compensation / board_pose /
homography 三处的重复实现。

## 修改文件

- `src/embodied_agent/robot/pose.py` — 迁入 `wrap_yaw_deviation_deg`（函数体逐字保持，
  含 ±45°/0° 浮点吸附）与 `mean_frame_angle_deg`（新增 `min_resultant` 关键字参数，
  默认 0.5 保持 board_pose 既有行为；`_MEAN_ANGLE_MIN_RESULTANT` 常量随迁）
- `src/embodied_agent/calibration/compensation.py` — 删除 `wrap_yaw_deviation_deg`
  定义与 `__all__` 条目，改为 import 复用
- `src/embodied_agent/calibration/board_pose.py` — 删除 `mean_frame_angle_deg` 定义、
  常量与 `__all__` 条目，改为 import 复用
- `src/embodied_agent/vision/opencv/homography.py` — 删除 `_fold_square_angle` 与
  内联 4θ 合并；`transform_angle` 改用共享函数并显式传 `min_resultant=None`
  （仅 2 个方向估计、无冗余度，有意关闭守卫），断言收窄 `float | None`
- import 迁移：`agent/workspace.py`、`calibration/compensation_store.py`、
  `calibration/compensation_session.py`、`calibration/placement_migration.py`
- 测试：`tests/agent/test_compensation.py`（吸附边界新增 3 例）、
  `tests/agent/test_board_pose.py`（守卫关闭行为新增 1 例）、
  `tests/agent/test_compensation_session.py`（仅 import 行）、
  `tests/vision/test_opencv_tracer.py`（跨实现一致性新增 1 例）
- 文档：`docs/design/coordinate-system.md`（transform_angle 伪代码段与 §5 对照表
  更新为引用共享函数）、`robot/AGENTS.md`、`calibration/AGENTS.md`、`vision/AGENTS.md`

## 新增/变更的功能点

- 全库 mod-90 折叠与 4θ 圆平均各只剩 `robot/pose.py` 一处实现
- **唯一语义变化点**（issue 定案）：homography 侧折叠在 ±45°/0° 边界 ±1e-9° 内
  落到吸附值；已确认所有下游阈值（1.5°/3°/8°/10°）远离吸附带、无 `==` 边界比较
- 实现注记：统一折叠的 `fmod + 修正` 与旧 `%` 在负被除数路径存在结合律舍入差异，
  全量扫描 1440 样本实测非边界最大差 1.4e-14°（ulp 级，1392/1408 逐位相等），
  一致性测试按 `== or <1e-12` 断言

## 测试结果

- `uv run pytest tests/ -q`：1453 passed, 2 skipped（speech 模型缺失，环境预存跳过，
  与本改动无关）
- `uv run ruff check src/ tests/`：通过
- `uv run ruff format src/ tests/`：通过

## 遗留问题或下一步

- PR 合并仅在主会话执行（base = `feat/issue-373-env-atomic-write`）
- #369 其余 sub-issue 接续推进
