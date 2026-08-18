# 2026-08-18 断开 simulator world↔renderer 循环依赖与 world→camera 数学错位（issue #526）

分支 `fix/526-sim-break-cycle`（基线 sim @ 131b420），三个功能提交 + 本日志。

## 修改文件

- `src/robot_protocol/pose.py`：新增 `quaternion_to_rotation_matrix`（自 simulator/camera.py 迁入，函数体逐字一致，docstring 重写为底座公共原语定位）
- `src/simulator/camera.py`：删除该函数，改从 robot_protocol.pose 导入
- `src/simulator/entities.py`：新增任务卡几何常量 `CARD_HALF_X/CARD_HALF_Y/CARD_Z`（自 renderer.py 下沉，与 PLATE_* 同模式）
- `src/simulator/renderer.py`：删除三常量定义改读 entities；数学函数改从底座导入
- `src/simulator/world.py`：math 改从底座导入（删 camera import）；panel_view 内对 renderer 的延迟导入整体删除（TABLE_HALF_EXTENT 用本模块常量），world 不再 import renderer/camera，循环彻底断开
- `src/simulator/web/app.py`：CARD 常量改从 entities 导入
- `tests_simulator/test_panel_ux.py`、`test_world_model.py`：import 路径同步
- `tests/protocol/test_pose.py`（新建）：底座姿态数学直测（已知值 + rotate_vector 互证，5 用例）
- `tests/AGENTS.md`、根 `AGENTS.md`、`src/simulator/AGENTS.md`：文档同步

## 新增/变更功能点

纯符号搬移 + 导入路径切换，行为零变化（为 #527 子包重组扫清跨包循环障碍）：

- world↔renderer 模块级循环（原靠 panel_view 延迟 import 掩盖）断开
- world→camera 为借通用数学形成的错位依赖消除，四元数→旋转矩阵归位 ADR 0017 中立底座
- 旧导入路径干净切断，不留转发 re-export（用户决策；TABLE_HALF_EXTENT 的 renderer 重导出按 Q7 决策保留给 #527 处理）

## 测试结果

- `uv run pytest tests_simulator/ -n 4`：248 passed（含同世界同种子 render_jpeg 逐字节一致断言，守数值行为零变化）
- `uv run pytest tests/protocol/`：5 passed
- `uv run pytest tests/`：1521 passed, 16 skipped, 0 failed
- `uv run ruff check src/ tests/ tests_simulator/`、`ruff format --check`：全过
- 双轴评审（Spec + Standards）零发现，落档 `.scratch/reviews/fix/526-sim-break-cycle-{spec,standards}.md`

## 遗留问题 / 下一步

- `pose.py` 的 `rotate_vector` 内部仍内联同一矩阵公式——用户行为冻结决策有意保留；待 agent 侧统一时可改为复用新原语（合并 calibration 私有副本 `_rotation_matrix` 一并考虑，需 sim→building 同步后进行）
- #527（顶层 16 文件子包化）的前置断环已完成，可解除阻塞开工
- robot_protocol 新增符号仅存在于 sim 分支；building 侧将来消费（如 calibration 合并）前需一次 sim→building 同步
