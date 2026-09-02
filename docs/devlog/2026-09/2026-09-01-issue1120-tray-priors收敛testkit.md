# 2026-09-01 issue1120：六槽整板先验 _TRAY_PRIORS 三处手抄收敛 testkit

## 背景

issue #1120（全仓静态扫描 T02-agent 分块）发现六槽托盘先验几何（2×3、槽距 85mm、框角 5°）
在 agent 测试目录内逐字复制三份：`test_workspace.py`、`test_visual_search.py`（中文键，逐字相同）
与 `test_board_follow.py`（`T_` 英文键，同值），违反 tests/AGENTS.md 核心纪律 4
「测试数据收敛模块级 testkit、同目录不得各自复制」。独立复查判定真问题（低中）：当前三份
数值逐字一致、今天无分歧、无既有假绿；风险是未来漂移——85mm 槽距是生产阈值
（`workspace.py` `_POSITION_TRIGGER_M`/`_FOLLOW_SELECT_TOLERANCE_M` 注释的校准基准）的
agent 测试侧唯一编码，槽位几何一改必须同改三份，漏改一份三份仍全绿。

## 核实

- **三份逐字相同**：坐标值全同，仅键风格不同；文件注释互相指认（「与 test_board_follow 同真值/同形态」），
  是有意识手抄而非巧合。
- **#682 边界不豁免**：#682 定稿方案第 6 项「场景常量边界」把「槽位坐标」排除在收敛外，前提是
  「两文件本就不同值，非逐字重复」；本票三处逐字相同，前提不成立——是有意排除的边界之外，
  不构成豁免，应收敛到测试侧单点。
- **收敛目标只能是测试侧**：agent 生产侧无镜像托盘槽位几何常量（物理真相在 simulator，
  依赖方向禁止 agent import simulator），故 testkit_data.py 是唯一可行单点。
- **英文缝键不新增第二张表**：`T_` 键由 `WorkspaceObject.tray(color).constellation_key`
  （#390/#678 唯一生产者）派生。

## 变更

- `tests/embodied_agent/agent/testkit_data.py`：新增单一六槽真值
  `TRAY_SLOT_PITCH_M = 0.085` + `FRAME_ANGLE_DEG = 5.0` + 槽心网格（左下角红槽锚
  `(0.30, 0.40)`，列 +x / 行 +y 按槽距派生）→ `TRAY_PRIORS`（中文色 → 槽心坐标，
  mm 精度 `round(..., 6)` 消除浮点尾差，与原手抄字面量逐位一致）。
- `test_workspace.py` / `test_visual_search.py`：删本地 `_TRAY_PRIORS`/`_FRAME_ANGLE`，改
  import `TRAY_PRIORS`/`FRAME_ANGLE_DEG`；`test_visual_search` 内硬编码 `5.0` 一并收口。
- `test_board_follow.py`：删本地英文表与 `_FRAME_ANGLE`，`_TRAY_PRIORS` 改为
  `{WorkspaceObject.tray(color).constellation_key: xy for ...}` 派生，import `FRAME_ANGLE_DEG`。
- `test_vision_service.py`：三处 `expected_xy=(0.47, 0.40)`（同黄槽）改 `TRAY_PRIORS["黄"]`。
- 只改测试，`src/` 零改动；不删断言、不改期望值、不改场景数值语义。
- 明确不动：`test_board_pose.py` 的 `(0.30, 0.40)`/`(0.47, 0.40)`（L0 键语义无关说明点）、
  `step_testkit.py` `TRAY_XY`（三槽稀疏、补偿会话口径，另一套场景）。

## 验证

- 受影响 49 个测试全绿（test_workspace / test_visual_search / test_board_follow / test_vision_service）。
- 整个 `tests/embodied_agent/agent/` 407 个测试全绿（testkit_data 符号纯新增，不改既有符号）。
- `uv run ruff check src/ tests/` 通过。

## 遗留

无。复盘项：未来若槽距因真机托盘/仿真布局调整而变，只需改 `testkit_data.TRAY_SLOT_PITCH_M`
一处，派生全表与三测试文件自动跟随。
