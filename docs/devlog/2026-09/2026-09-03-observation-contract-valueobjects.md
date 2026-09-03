# 2026-09-03 观察数据契约值对象（Issue #1333 M0）

按 Issue #1333 实施归属决议（观察数据契约归 `src/embodied_agent/vision/models.py`，依赖单向 agent→vision）落地 M0：纯新增六个 frozen dataclass 值对象，不改动任何既有代码。

## 新增/变更功能点

`src/embodied_agent/vision/models.py` 追加（仅追加，模块 docstring 补观察数据契约一行说明）：

1. `ColorCandidate` — OpenCV 颜色检测统一候选（英文色名/像素中心/四角点/掩码面积/方向角/质量，quality 仅字段预留，派生口径后续批次实现）。
2. `ObservationSite` — 物理观察点先验（site_id/waypoint/priority/enabled/candidate_roles，先验非语义真值）。
3. `TaskCardPrecheck` — 任务卡大模型预检结构化结果（matches_expected_task/visible/complete/readable/parseable/issues/reason）。
4. `TraySlotObservation` — 槽观测分类输出（source 为 `Literal["direct_line","direct_color","propagated","block_marker"]` 四值）。
5. `BlockObservation` — 方块观测分类输出（size_mm 顶面规格 30/28，非高度）。
6. `ObservationSnapshot` — 一次采图不可变快照（引用 ColorCandidate/TraySlotObservation/BlockObservation/TaskCardPrecheck，capture_pose 用既有 RobotPose）。

全部 `@dataclass(frozen=True)`，`from __future__ import annotations` 下类间引用顺序安全；文件原有 `Literal`/`RobotPose` import 直接复用，无新增依赖；不写业务方法，纯数据类；文件无 `__all__` 故不追加。

## 测试结果

- 新增 `tests/embodied_agent/vision/test_observation_models.py`（L0 值对象契约锁，6 例）：每类可构造、不可变（赋值抛 `FrozenInstanceError`）；`ObservationSnapshot` 用 `robot_protocol.pose.RobotPose` 完整装配；`TraySlotObservation.source` 三个代表值（direct_line/direct_color/propagated）构造成功；只走公开字段断言。
- `uv run pytest tests/embodied_agent/vision/test_observation_models.py -v`：6 passed（3.66s）。
- `uv run pytest tests/embodied_agent/vision/test_service_pick_place_targets.py -q`：10 passed（1.94s），确认既有未破坏。
- `uv run ruff format` / `ruff check` 干净。

## 遗留问题 / 下一步

- quality 派生口径、观察点候选枚举（candidate_roles 语义）与检测消费链路属后续批次，M0 仅定字段。
