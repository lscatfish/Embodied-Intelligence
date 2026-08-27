# #932 robot：placement_* 前缀簇收编 robot/placement/ 域子包

纯位置迁移（零行为变化）：`robot/` 顶层 `placement_math.py`/`placement_composition.py` 两文件 `git mv` 进 `robot/placement/` 域子包并去前缀改名，沿用 calibration 域子包先例（#720），与「agent 模块目录收编与去重」母票同线。

## 目录树变化

before：

```
robot/
  client.py  service.py  waypoint.py  motion_hub.py
  placement_math.py  placement_composition.py
  lua/
```

after：

```
robot/
  client.py  service.py  waypoint.py  motion_hub.py
  placement/
    __init__.py      # 一行 docstring，零转发层（不 re-export，消费方直连文件路径）
    math.py          # 原 placement_math.py（PickTarget、nearest_square_alignment_rad、grip_eccentricity_offset_xy）
    composition.py   # 原 placement_composition.py（PlacementCorrectionStack、compose_raw_place_pose、compose_place_pose）
```

## 变更点

- `git mv` 两文件（文件历史保留），`placement/__init__.py` 新建（SPDX 头 + 一行中文 docstring，不 re-export 任何符号）。
- `placement/composition.py`：包内互引 1 条（`PickTarget` 改指 `robot.placement.math`）。
- 外部 import 共 15 条改指新路径（src 5 + tests 10）：`robot/service.py` 2 条、`vision/models.py` 1 条、`vision/service.py` 1 条、`cli.py` serve 内 1 条；测试侧 10 条（agent/step_testkit.py、test_placement_composition.py 2 条、test_robot_service.py 2 条、test_core_modules.py 2 条函数内、calibration/compensation_testkit.py、gui/test_placement_correction_routes.py、infra/test_logging.py 函数内）。
- `robot/AGENTS.md`：文件地图两条合并为 `placement/` 域子包条目（职责描述原文保留、路径改写），「关键约定」中位姿合成落点改指 `placement/composition.py`。
- 函数签名/逻辑/文档字符串零改动；`robot_protocol.placement_math`（协议底座共享数学）零触及，二者仅词根相近、互不 import。

## 测试结果

- `uv run ruff format src/ tests/`：425 files unchanged；`uv run ruff check src/ tests/`：全过。
- 全量 `uv run pytest tests/`：2032 passed / 21 skipped / 1 failed——唯一失败 `e2e/test_task2_linked_flow.py::TestAllDoneRound::test_task1_then_task2_reaches_all_done@webgl_gpu` 为全量并发负载下 wait_until 60s 超时，单独重跑 13s 通过（环境性 flaky，与本票无关，该文件零触及本票改动面）。
- 验收子集 `tests/embodied_agent/agent/ calibration/ gui/ infra/`：1098 passed 全绿。
- 残留扫描 `grep -rn "robot.placement_math\|robot.placement_composition\|robot import placement_" src/ tests/ tools/`：代码零残留；余下 5 处均为文档/docstring 叙述性引用（见遗留问题）。

## 遗留问题（票外，待 issue）

> 以下前两条及第三条中 coordinate-system.md 索引表部分已随「打回批次」修复（见下节）；robot_protocol 两处 docstring 亦已随 #938 修复。

- `src/robot_protocol/pose.py:9`、`compensation_math.py:147` docstring 中 `PickTarget` 落点仍指旧路径 `robot/placement_math.py`（本票明令禁改 robot_protocol，未随迁）。
- `src/embodied_agent/calibration/AGENTS.md:59`「board/pose.py 复用 `robot/placement_math.py` 共享原语」为 #679 下沉时漏更的过时引用（board/pose.py 实际 import `robot_protocol.placement_math`，本票前已悬空，非本票造成；白名单禁改）。
- `docs/design/coordinate-system.md` 文件索引表两行仍指旧路径（白名单禁改，待后续文档票统一收口）。

## 打回批次（#938 文档收口并入本分支）

双轴评审（可合入、0 阻断）后按用户决策将文档收口票 #938 并入本分支修复，含评审 S1 漏网补全：

- `docs/design/coordinate-system.md`：:193 正文设计叙述 `compose_place_pose` 落点、:239/:248 文件索引表两行 → `robot/placement/{math,composition}.py`。
- `docs/任务二全流程与误差修正体系.md`:222 §11 证据索引 → `robot/placement/composition.py`。
- `src/robot_protocol/pose.py`:9、`compensation_math.py`:147 docstring `PickTarget` 落点 → `robot/placement/math.py`。
- `src/embodied_agent/calibration/AGENTS.md`:59：按事实改写为「复用 `robot_protocol.placement_math` 共享原语（issue #386 引入、#679 下沉底座，本模块 import 直连）」——原句为 #679 下沉漏更的既有悬空。
- 明确不改：`src/robot_protocol/placement_math.py:5`（「原属…下沉」沿革叙述）、`calibration/AGENTS.md:52`、`CHANGELOG.md:99`、历史 devlog/归档 spec。
- 计数勘误（评审 S2）：上文外部 import 总数 13/8 更正为 15（src 5 + tests 10）。
- 验证：`uv run --no-sync ruff check src/robot_protocol/pose.py src/robot_protocol/compensation_math.py` 通过；全仓旧词根 grep 现行悬空引用清零（余量均为合法词根 `robot_protocol.placement_math` 与历史档案）。
