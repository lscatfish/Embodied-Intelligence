# 2026-08-14 issue #388：板变换施加器与全板观测编排单点化

母 issue #368 的唯一 sub-issue。**只收编实现位置，业务行为零变化**——两侧全部业务差异以参数注入保留。

## 修改文件

- `src/embodied_agent/calibration/board_pose.py` — `BoardTransform` 新增施加器方法：`apply_points`（点集，键语义无关）、`apply_point_list`（点列表/排除圆心）、`apply_frame_angles`（真实 Δθ 叠加后 mod-90 折叠）、`apply_slot`（单槽传播，None 框角保持 None）；模块 docstring 补施加器定位
- `src/embodied_agent/calibration/board_observation.py` — **新建**：全板观测编排单点 `observe_board()`（亮灯→GETPOSE→detect_trays_multi→已放块 detect_blocks_multi(PURPOSE_TRAY_BLOCK_TOP)→按先验选槽→灭灯 try/finally）+ `BoardObservation` 类型（自 agent/tasks/board_follow.py 迁入）；六差异面（颜色集/waypoint/先验查询 slot_prior/placed 清单/证据 scope/返回消费）全部参数注入，不 import MappingStation
- `src/embodied_agent/agent/workspace.py` — `_apply_board_transform` 三件套（T_ 先验点集/框角集/排除圆心）改用施加器
- `src/embodied_agent/calibration/compensation_session.py` — `_try_session_board_follow` 三件套改用施加器（record_anchor 同步与 `_anchor_slots` 整体替换留会话侧）；`_observe_board_in_session` 退化为薄调用（保留方法名，行为锁测试 `test_session_observation_uses_placed_block_centers` 调用点与断言未动）；新增 `_anchor_prior` 适配器
- `src/embodied_agent/calibration/compensation_store.py` — `with_board_follow` 缺测槽传播改走 `apply_slot`（观测优先合并、缺测传播决策、`board_yaw_offset_deg` 累计不折叠留 store）
- `src/embodied_agent/agent/tasks/board_follow.py` — 删除本地 `BoardObservation` 定义与 `_nearest_to_prior`，改 import + re-export；`observe_board_at` 退化为薄调用；新增 `_mapped_prior` 适配器
- `tests/agent/test_board_pose.py` — 新增 `TestBoardTransformApply` 边界测试（空集/键语义无关/mod-90 折叠/None 框角保持），既有断言未动
- 文档：`calibration/AGENTS.md`（board_pose.py 条目 + 新增 board_observation.py 条目 + 板位姿裁决归属约定）、`agent/AGENTS.md`（board_follow.py 条目）、`docs/任务二全流程与误差修正体系.md` §11 证据索引

## 新增/变更的功能点

- 施加循环、全板观测编排在全仓库各只剩一处实现；5 个调用点（workspace `_apply_board_transform`、session 三件套、store `with_board_follow`、session `_observe_board_in_session`、任务 `observe_board_at`/`_nearest_to_prior`）全部改为复用
- 无对外签名/语义变化：`observe_board_at`、`BoardObservation`（re-export）、`_observe_board_in_session`、`with_board_follow` 均保持原形态

## 零行为变化核对

- 先验缺失取首个候选、槽观测优先带框角、块中心顶替 frame_angle=None、亮灯 try/finally、placed 为空不发起块检测、颜色集口径（会话英文去重/任务固定全六色中文）、waypoint 来源、证据 scope 仅任务侧——逐条与旧实现比对一致
- 被迫行为变化：**无**

## 测试结果

- 行为锁测试（tests/agent：board_pose/workspace/board_follow/compensation_store/compensation_session/visual_search）123 passed，断言未动
- tests/replay/test_e2e_replay_search.py 1 passed
- 全量 `uv run pytest tests/`：1460 passed, 2 skipped（speech 模型不可用，既有跳过项）
- `uv run ruff check src/ tests/` 与 `ruff format --check` 通过

## 遗留问题

- 无。#388 验收项全部落地；后续 #378（board-follow 接缝擦净）在同一区域接续。
