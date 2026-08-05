# 2026-08-05 place_verify 放置后复检测量工具（issue #258）

新增 `tools/place_verify/` 放置后复检测量工具：机械臂自动往返循环，量化执行端放置误差，按“槽内放置 / 空区放置”分组统计，全部数据落盘 `data/place_verify/`。

本工具按“依赖规则翻转”后的 `tools/` 形态实现：测量逻辑在工具包内闭环，复用 `src/embodied_agent/` 的检测、单应目录、task2 运动边界、放置校正等公共能力；`src/`、配置文件、`.env` 零改动。

## 本次修改了哪些文件

- `tools/place_verify/main.py`：argparse CLI + 组合根装配（RobotService、OpenCVDetectBackend、Task2Motion、ΔT_mean provider）。
- `tools/place_verify/verify_session.py`：`PlaceVerifySessionService` 往返循环编排、复检采样、双保险交互、失败停止与落盘。
- `tools/place_verify/analysis.py`：纯计算模块（`PlaceSample`、`GroupStats`、分组统计、`render_report`），零 I/O。
- `tools/place_verify/tests/test_analysis.py`：纯计算测试。
- `tools/place_verify/tests/test_session.py`：组合根 fake 测试（假臂、假运动边界、打桩检测后端）。
- `tools/place_verify/README.md`：新建，包规约（创建时间、贡献人、功能清单、用法、落盘说明、判定树、测试命令）。
- `tools/README.md`：工具列表表新增 `place_verify/` 一行。
- `tools/AGENTS.md`：工具清单地图表新增 `place_verify/` 一行。
- `docs/devlog/2026-08/2026-08-05-place-verify复检测量工具.md`：本日志。

## 新增/变更的功能点

- **往返循环复检**：每轮产生 2 个样本。
  - `into_tray`：源区抓块 → 放托盘槽 → 回 target 块+框同帧复检（槽内物块顶层解算）。
  - `onto_source`：从槽抓回 → 放源区（首轮实测原始位，固定）→ 回 source 复检。
- **测量口径 = 生产口径**：
  - task2 三段抓放挡位（`MotionConfigurationRepository` 快照）；
  - 亮灯拍照 + `OpenCVDetectBackend` 检测（含观察位门槛 Z±5mm / 旋转±1°）；
  - 托盘底板层现测框中心、槽内物块顶层 `anchor_z`；
  - ΔT_mean 生效值经 `PlacementCorrectionStore` + 源区/托盘底板/槽内顶层三类标定指纹绑定。
- **双保险交互**：
  1. 启动前打印目标位清单（槽位/源区目标、Z、task2 挡位、ΔT_mean、输出目录、轮数），等回车确认后动臂。
  2. 第一轮每次下降/释放前回车确认，之后自动运行。
- **失败停止语义**：复检未检出块 / 抓放失败 / 位姿门槛拒绝 → 当轮标记 `failed`（含原因与已知指令），循环停止；已采样本与 `report.txt` 照常落盘，不自动重试。
- **数据落盘**：`data/place_verify/<时间戳>/` 下生成 `samples.json`、`report.txt` 及每轮每方向复检 JPEG（如 `r01_into_tray.jpeg`）。
- **判定树**：
  - 槽内 ≈ 空区 → 吸盘/释放通用扰动；
  - 槽内 ≫ 空区 → 框壁交互；
  - 均值向量显著非零 → 系统偏置可补偿；均值 ≈ 0 散布大 → 随机扰动。

## Code-review 修复点

本次实现过程中按 review 意见补齐以下细节：

- **指令 yaw 取 ΔT_mean 生效后的法兰位姿 rz**：在 `verify_session.py` 中放槽与放源区均通过 `robot.compute_place_target()` 合成位姿，指令 yaw 取合成后位姿的 `rz`，对齐生产 `compute_raw_place_target` 语义，而非直接使用块检测角。
- **抓放失败与位姿门槛失败也落 `failed` 样本**：`verify_session.py` 的 `_run_round` 异常处理统一捕获 `PlaceVerifySessionError` 以外异常，记录已知指令、位姿与失败原因后停止循环；并补充 `test_session.py` 中吸盘释放失败、观察位姿态超门槛的用例。
- **槽内复检补亮灯**：`verify_session.py` 中槽内同帧复检（`detect_colors`）前后显式开关灯，与生产检测口径一致。
- **ΔT_mean provider 每次放置现算**：`main.py` 中 `_build_correction_provider` 不建立校正会话，而是每次调用 `PlacementCorrectionStore.current_correction(fingerprints)` 读盘计算，量级 ms，语义与生产热路径一致。
- **编排模块改名 `session.py` → `verify_session.py`**：`tests/deploy` 会把 `deploy/linux/speech_dist/` 插进 `sys.path`，其中的 `session.py` 先占 `sys.modules`，组合跑 `pytest tests/ tools/place_verify/tests` 时 `from session import ...` 撞名（ImportError）；改名为全仓唯一后消除。

## 测试结果

- `uv run pytest tools/place_verify/tests -q`：23 passed（`test_analysis.py` 8 个 + `test_session.py` 15 个）。
- `uv run pytest tests/ -q`：996 passed, 8 skipped。
- 组合回归 `uv run pytest tests/ tools/place_verify/tests -q`：1019 passed, 8 skipped（改名后）。

## 遗留问题或下一步计划

- 测量结论需待现场真实执行后分流：若确认系统偏置，补偿参数调整将单独建 issue 跟进；若属随机扰动，再评估是否需要硬件/流程优化。
- `vm_smoke_server` / `aubo_smoke_server` 冒烟手动联调未做；按当前 spec 这不是验收必须项，后续如需在无真机环境下跑通 place_verify，可补充对应 smoke 场景。
