# 2026-08-14 仿真世界模型与坐标骨架（issue #403）

## 修改文件

- 新增 `src/embodied_agent/simulator/`：
  - `errors.py` — 业务异常（SpringOverCompressionError / WorkRadiusExceededError / EmptyGripperError / GripperBusyError）
  - `spring.py` — 吸盘弹簧模型（静止长度 0.06m、最大压缩 0.08m、最小密封量 0.01m、法兰朝下四元数常量）
  - `entities.py` — Block / Tray / TaskCard / Workbench / ToolHead dataclass 实体
  - `world.py` — SimWorld：坐标换算、move_flange / grip / release / randomize_layout / snapshot
  - `layout.py` — 默认布局工厂 default_world()
  - `AGENTS.md` — 模块文档
- 新增 `tests_simulator/test_world_model.py`（19 个用例）
- 根 `AGENTS.md`：模块导航表新增 simulator/ 行、根目录速查表新增 tests_simulator/ 行
- `src/embodied_agent/AGENTS.md`：子模块文档索引新增 simulator/ 行

## 新增功能点

- 纯 Python、无 I/O、无 asyncio 的世界数据模型：基座原点 + 工作台（可锁定）+ 工具头（法兰 RobotPose + 弹簧吸盘 + 腕部相机偏移）+ 六色方块×6 + 2×3 六槽托盘 + 任务卡×2
- 工作台局部系 ↔ 机器人基坐标系纯 yaw 平面刚体变换（往返一致），严守 docs/design/coordinate-system.md；四元数数学直接复用 robot/pose.py
- 弹簧语义：`tip_z = max(flange_z - L, surface_z)`，压缩量超限抛 SpringOverCompressionError（物理不可达，不兜底）
- grip：吸盘中心（法兰 XY 投影）阈值半径 0.01m 内最近方块 + 压缩量 ≥ 最小密封量 → 绑定随法兰走（含 rz 旋转跟随）；未吸到返回 None（正常业务结果）
- release：就地落点 + 世界级种子化微扰（±0.0005m / ±0.5°），判定落槽并记录槽颜色与颜色匹配——允许放错颜色，暴露 agent 逻辑错误
- move_flange 工作半径校验（≤ 0.8865m，到基座原点 3D 距离），越界抛异常；运动时长模拟归后续 TCP ticket
- randomize_layout(seed)：独立 random.Random(seed)，不污染全局/世界微扰流；同种子完全复现；方块散摆做不重叠拒绝采样
- snapshot() → 可 JSON 序列化 dict（供面板状态推送与测试断言）

## 测试结果

- `uv run pytest tests_simulator/ -v`：19 passed（约 3s）
- `uv run ruff check src/embodied_agent/simulator/ tests_simulator/`：通过
- `uv run ruff format src/embodied_agent/simulator/ tests_simulator/`：已格式化
- 注：pyproject testpaths 仅 tests/，tests_simulator 用显式路径运行（按计划未改 pyproject）

## 遗留问题 / 下一步

- 渲染器、仿真 TCP 服务（8888 协议替身）、Web 面板状态推送为后续 ticket
- camera_to_suction_dx/dy 当前仅存档，视觉取像解算（模拟拍照）在后续视觉仿真 ticket 接入
- worktree 在 `D:/code/ei-sim-403`（分支 sim-403-world-model，因 `sim/` 前缀与已有 `sim` 分支 ref 冲突而改用连字符命名）
