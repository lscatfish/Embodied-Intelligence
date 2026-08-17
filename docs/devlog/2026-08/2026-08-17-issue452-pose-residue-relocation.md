# 2026-08-17 归置 robot/pose.py 任务域内容（PickTarget + 任务域数学，issue #452）

## 背景

#448（ADR 0017）把线路协议原语抽到中立底座包 `src/robot_protocol/`，`embodied_agent` 全量改 import 并彻底删除旧实现。`robot/pose.py` 经 #448 重写后只剩非协议原语的任务域残留：`PickTarget`（视觉→机器人数据契约）与任务二方块/框角数学（`nearest_square_alignment_rad` / `wrap_yaw_deviation_deg` / `mean_frame_angle_deg`）。#452 要求把这些残留归置到贴合语义的独立模块，协议原语已由底座承接，任务域内容迁出后 `pose.py` 此文件名可退场。

## 方案

模块内容本身就是 #452 要保留的全部任务域内容（无协议原语残留），因此直接采用 issue 建议的落点 `robot/placement_math.py`，以 `git mv` 改名保留文件历史，同步更新全部 import 与文档引用。

## 修改文件

- `src/embodied_agent/robot/pose.py` → `src/embodied_agent/robot/placement_math.py`（`git mv` 改名；模块 docstring 更新，去掉"归置到独立模块见 issue #452"待办措辞，改为改名来源说明）
- `src/embodied_agent/robot/service.py`、`placement_composition.py`：import `PickTarget` / `nearest_square_alignment_rad` 改指 `placement_math`
- `src/embodied_agent/vision/models.py`、`vision/opencv/homography.py`：import 改指 `placement_math`
- `src/embodied_agent/calibration/compensation.py`、`compensation_session.py`、`compensation_store.py`、`placement_migration.py`、`board_pose.py`：import 改指 `placement_math`；`compensation.py` 内一处注释引用同步
- `src/embodied_agent/agent/workspace.py`：import `wrap_yaw_deviation_deg` 改指 `placement_math`
- `tests/agent/test_compensation.py`、`test_board_pose.py`、`test_compensation_session.py`、`test_core_modules.py`、`test_placement_composition.py`、`test_robot_service.py`、`tests/infra/test_logging.py`、`tests/gui/test_placement_correction_routes.py`：import 改指 `placement_math`
- `src/embodied_agent/robot/AGENTS.md`：文件地图 `pose.py` 条目改名 `placement_math.py`
- `src/embodied_agent/vision/AGENTS.md`、`calibration/AGENTS.md`：共享原语引用改指 `robot/placement_math.py`；`calibration/AGENTS.md` 中协议原语/`RobotPose.to_dict` 引用顺带修正到 `robot_protocol.pose`（#448 遗留的陈旧路径）
- `src/robot_protocol/pose.py`：docstring 中任务域概念落点改指 `embodied_agent/robot/placement_math.py`
- `docs/design/coordinate-system.md`：`RobotPose` 引用修正到 `robot_protocol.pose`、任务域数学引用改指 `placement_math.py`、文件索引表拆分补 `robot_protocol/pose.py` 与 `robot/placement_math.py` 两行
- `src/simulator/robot_server.py`、`camera.py`：注释中 `robot/pose.py`（#448 后已是陈旧路径）改为 `robot_protocol.pose`

## 功能点

- `PickTarget` 与三个任务域数学函数不再位于 `robot/pose.py`，import 全部改指 `robot/placement_math.py`，`pose.py` 文件名退场
- 协议原语唯一实现地在 `robot_protocol.pose`/`robot_protocol.speed`（ADR 0017），本模块不重复定义

## 测试结果

`uv run pytest tests/ -q -n 0`：**1522 passed, 10 skipped**（xdist 并行 `-n auto` 在沙箱环境不可用，改单进程 `-n 0` 运行）。

`uv run ruff check src/ tests/`：全部通过。

## 遗留问题或下一步计划

- 历史文档（`docs/devlog/`、`docs/archive/specs/`、`docs/adr/0017-robot-protocol-base.md`）中 `robot/pose.py` 引用为当时记录，保持原样不改
- PR 合入 `building` 后为 issue #452 添加 `completed` 标签（按 issue-tracker 约定，issue 不关闭，合入 `main` 时再关闭）
