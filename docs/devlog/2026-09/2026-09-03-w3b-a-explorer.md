# 2026-09-03 W3b-A：ObservationExplorer 探索编排（issue #1333）

## 新增/变更

- `src/embodied_agent/agent/observation/explorer.py`（新建）：`ObservationExplorer`
  运行时区域探索唯一 I/O 编排者（#1333 方案 §2 + 模块级 grilling 6/7 v2 决议）：
  - `discover`：session_id 隐式重置 → `sites_for(role)` priority 序候选 →
    `eligible_waypoints` 过滤未示教/20mm 重复 → 每轮 checkpoint/移动（role→运动
    映射）/采帧（`VisionService.capture_observation` 唯一入口）/空帧原地复拍一次/
    单帧评估；CONFIRMED 即落绑定发布返回，否则按语义角色会话累计失败计数，
    达 `failure_limit`（默认 3）停止遍历；终态绑定 CANDIDATE 优先于 UNRESOLVED。
  - `capture_at_current`：不移动不评估不发布的单步采图入口（session 不符抛
    ValueError）；`invalidate`：区域级失效（每 role 落 UNRESOLVED 绑定、revision
    递增、重新发布）；`snapshot`：会话快照查询。
  - revision 从 1 起单调递增，每次采图（含复拍/capture_at_current）与每次快照
    发布各消耗一个，帧与快照共享序列；快照 `relations` 恒空（固连关系唯一事实源
    在 workspace，不镜像）。
- `src/embodied_agent/agent/observation/assessment.py`：末尾补纯函数
  `candidates_by_color`（像素候选按英文色名分组，保持插入序，规范授权先行落位；
  并行批次 W3b-B1 如重复实现，合并时保留任一份）。
- `agent/observation/__init__.py`：文件地图补 explorer.py（去掉 W3b 接入预留句），
  导出 `ObservationExplorer`/`candidates_by_color`。
- `src/embodied_agent/agent/AGENTS.md`：observation 目录条目补 explorer.py 一行。
- 日志事件（agent 域）：`explore_start`/`explore_skip_site`/`explore_empty_recapture`/
  `explore_site_failed`/`explore_region_confirmed`/`explore_exhausted`。

## 测试结果

- 新建 `tests/embodied_agent/agent/observation/test_explorer.py` 九用例（L2 行为
  测试：FakeVision 帧回放 + RecordingRobot/FakeMotion 留痕 + 真实
  AssemblyWorkspace/ObservationSiteStore），`uv run pytest
  tests/embodied_agent/agent/observation/ -q` 全绿（9 passed）。
- `uv run ruff format src/ tests/` 与 `uv run ruff check src/ tests/` 通过。

## 遗留问题 / 下一步

- 任务二 bootstrap 接入（discover 的生产唯一调用点）与 prior.py 旧链路退役归
  W3b 后续批次。
- W3b-B1 合并时处理 `candidates_by_color` 潜在重复（同签名纯函数，二选一）。
- 评估判据常量未校准（待 #1351 实测），W3b-A 未改闸值。
