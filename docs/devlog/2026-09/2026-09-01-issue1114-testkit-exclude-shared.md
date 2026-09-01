# issue1114：FakeCompensationVision 复刻生产就近排除——抽共享纯函数 select_candidates

## 背景

复查票。`exclude_near` 就近排除算法（20mm 内同色候选判为「已放置的方块」）存在双份实现：
生产 `VisionService._select`（`vision/service.py`）一份，测试替身
`FakeCompensationVision.find_tray_detailed`（`step_testkit.py`）逐条复刻了一份
（`math.hypot(...) < DISAMBIGUATE_THRESHOLD_M` + `excluded=True` + `reason="near_placed_object"`），
属测试治理债务（tests/AGENTS.md 纪律 4「fake 不得重写业务算法」违规点）。

发展历史核对：

- #310/#311 定稿单一所有权：排除状态归调用方（任务二/补偿会话），排除算法全归 VisionService。
  commit `bde70ff8`（#310）把同一份排除循环从补偿会话生产代码里删除，改为把排除点透传给
  VisionService；**同时**把该循环原样请回了测试 fake（当时 fake 在 test_compensation_session.py）。
- #682（`dd4e2be1`）fake 家族收敛迁入 `step_testkit.py`，排除循环随迁。
- #311（`1814f4e0`）生产侧把 `_select` 排除集从「world.placed_positions + 调用方 exclude_near」
  改为「仅调用方 exclude_near」（视觉不再持有任务二状态），距离规则与 reason 字符串未变；
  fake 因阈值从生产 import，无数值漂移，规则本体仍是第二份实现。

事实核对结论（与票面一致）：

- 生产 `_select` 是纯形态：入参 `list[VisionObject]` + `hint_xy`/`pixels`/`exclude_near`，
  仅用 staticmethod `_base_xy`，不碰实例状态，可直接抽模块级纯函数。
- fake 排除循环承重：`test_session_placed_same_color_excluded_from_ambiguity` 的判据来源就是
  fake 自己的副本（会话 `_find_tray_and_guard` 只从 `candidates` 重算 `available`，不读 `selected`）。
- 规则并非零覆盖：`test_measure_placement.py::TestExcludeNear`（真实 VisionService）、
  `test_vision_service.py` 三分支、`test_selection_evidence.py` 已锁定生产语义；残留问题是
  「会话级用例对该规则自证」，非「规则无覆盖」。
- fake 可产出生产永不产出的非法形状（`selected` 指向 `excluded=True` 候选），但会话不读
  `.selected`，该形状是潜在结构气味，非活跃 bug。

## 方案

采用票面首选（纪律 4 官方出口「抽成不依赖 I/O 的独立模块供测试直接 import」），不采用备选
（fake 检出阶段按 exclude_near 过滤）——备选只是把同一段 `hypot < 阈值` 规则换了个「检测器」
措辞，仍留第二份实现，漂移风险不减。

- `vision/service.py` 新增模块级纯函数 `select_candidates(objects, *, hint_xy, pixels,
  exclude_near) -> VisionSelectionResult`（含就近排除 + hint 最近选择 + 全排除/多候选分支，
  与 `_select` 原体逐行一致）；`_base_xy` 同步提为模块级函数（`base_position` 改指）。
- 生产 `VisionService._select` 改为委托 `select_candidates`。
- `step_testkit.py` `FakeCompensationVision.find_tray_detailed` 改建 `TrayObject` 列表后直接
  调 `select_candidates`，删除本地排除循环与 `DISAMBIGUATE_THRESHOLD_M` 导入；返回值由
  `SimpleNamespace` 变为真实 `VisionSelectionResult`（与生产同形，顺带消除「selected 指向
  excluded 候选」的非法形状）。

## 改动（分支 fix/issue1114-testkit-exclude-shared，基于 building）

- `src/embodied_agent/vision/service.py`：抽 `select_candidates` 纯函数 + 模块级 `_base_xy`；
  `_select`/`base_position` 委托。
- `tests/embodied_agent/agent/step_testkit.py`：`find_tray_detailed` 委托共享纯函数，删本地
  排除循环。

## 测试结果

- ruff format / check 通过（全仓 472 文件已格式化）。
- 受影响测试：agent/calibration/vision 三目录 1033 passed；e2e 联动 3 passed。
- 全量 `uv run pytest tests/`：2211 passed, 21 skipped。

## 遗留

- 无。`FakePlacementVision.find_tray_detailed` 本就不做排除循环（只返回
  `excluded=False` 候选），不在违规点内，未改动。
