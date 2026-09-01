# ADR 0017：中立协议底座包 robot_protocol——解耦 Agent 与 Simulator 两大顶层模块

- **状态**：已接受（2026-08-17，grill-with-docs 会话用户逐项拍板）
- **关联**：Issue #448（中立底座实施票）、#449（sim 独立启动入口实施票）、#439（症状级：sim 测试被 building 内部重构打碎）、#424 / #401（前例：Agent 内部重构连带打伤 sim）；ADR 0013（放置校正真值语义，四元数原语同源）

仓库现有两个并列顶层大模块 `src/embodied_agent/`（Agent 主控）与 `src/simulator/`（仿真世界），二者经同一套 TCP 线路协议互通，但 sim 生产代码直接 import 了 embodied_agent 包内实现（`RobotPose` / `rpy_to_quaternion` / `normalize_speed_gear` / `get_logger`），导致 Agent 侧内部重构（如 #424 删除 `transform/`、#401 改 `load_all` 签名）连带打碎 `tests_simulator/`（#439）。本 ADR 决定：把线路协议原语抽到双方共同依赖的中立底座包 `src/robot_protocol/`，并给 sim 建立独立启动入口，从代码与工程/启动两个层面消除跨大模块耦合。

## 决策

1. **新建中立底座包 `src/robot_protocol/`**（与 `embodied_agent`、`simulator` 并列的顶层包，纯值类型/纯数学/常量，无 I/O、无服务对象、仅依赖 math/numpy）。承载：
   - `pose.py`：位姿值类型 `RobotPose`（含 `to_command_args` / `from_command_string` / `to_dict` / `from_dict` 与 `rx/ry/rz` 属性；`float()` 包装序列化格式与标定层内容指纹契约不动，issue #399）+ 完整四元数/RPY 数学原语（`quaternion_to_rpy` / `rpy_to_quaternion` / `normalize_quaternion` / `quaternion_angle_deg` / `quaternion_multiply` / `quaternion_inverse` / `rotate_vector`）；
   - `speed.py`：`SpeedGear` 五挡枚举 + `normalize_speed_gear` + `PickPlaceSpeeds`。
   - RPY/坐标约定对齐 `docs/design/coordinate-system.md`（底座数学的唯一规格源）。

2. **embodied_agent 全量改 import 并彻底删除旧实现**（不留 re-export 兼容层）。`robot/pose.py`、`robot/speed.py` 的协议原语全部改指向 `robot_protocol`；23 文件 127 处 `RobotPose` 消费点等机械改 import。`PickTarget` 与任务域数学（`nearest_square_alignment_rad` / `wrap_yaw_deviation_deg` / `mean_frame_angle_deg`）不是线路协议原语，留在 embodied_agent（本轮暂留 `robot/pose.py` 原地；归置到独立模块另立 issue 追踪）。

3. **协议消息层（`MOVEJ`/`GETPOSE` 等命令的构造/解析）刻意不抽成共享层**。Agent 发包侧（`robot/client.py`）与 sim 收包侧（`robot_server.py`）各自维护同一线路协议，两侧实现漂移由 e2e 测试（真 RobotClient/VmClient 打 sim）锁字节暴露——这是对抗协议漂移的有意设计，而非未能抽取的技术债。

4. **sim 独立启动入口（一档）**：新建 `simulator/cli.py` 承载 `embodied-sim` 命令，`pyproject.toml [project.scripts]` 注册；端口/image_dir 默认值不再取 `AppConfig`，改由 sim 自己的 `SimSettings(BaseSettings)` 从 `.env` 实时加载（CLI 显式参数 > .env > 内置默认 8888/8000/`./data/images`）；runner 与 CLI 日志改用 stdlib logging（摘除 `get_logger` 与 loguru sink）。旧入口 `embodied-agent sim` 保留薄转发并打印 deprecation 提示，后续移除另立 issue。本轮不拆独立 uv 工程（二档，待底座落地后另行评估）。

5. **分支联动**：底座先落 building 集成线；sim 分支 sync building 后把 import 切到底座，随 sync PR 回合 building。`tests_simulator/` 跟随 sim 分支维护（sim 分支为模拟器开发线，building 上那份为同步快照）。**（2026-09-02 作废：sim 分支停用冻结，模拟器开发线并入 building，`tests_simulator/` 随 building 统一维护）**

## Considered Options

- **方案 B：sim 自持一份协议原语**：被否决。违反 AGENTS.md「同一功能禁止重复实现」，协议数学两处实现漂移风险。
- **底座放 embodied_agent 内子包**：被否决。无法达成"sim 不 import embodied_agent"的解耦目标。
- **re-export 兼容层**：被否决。用户选全量改 import + 彻底删除旧实现，避免"两处名字来源"与残留误导。
- **协议消息层一并抽**：被否决。两侧各自维护 + e2e 锁字节是防漂移手段（见决策 3）。
- **拆独立 uv 工程**：本轮不做（二档），留待底座落地后评估。

## Consequences

- 后续 building 内部重构不再连带打碎 sim 测试（#439 类问题根除）。
- wheel 打包需在 `[tool.hatch.build.targets.wheel] packages` 增加 `src/robot_protocol`。
- 根 `AGENTS.md` 模块表/依赖方向、`src/simulator/AGENTS.md`、`src/embodied_agent/AGENTS.md`、`simulator/README.md` 需同步更新（含 `embodied-agent sim` → `embodied-sim` 表述）。
- `PickTarget`/任务域数学归置到独立模块、删除 `embodied-agent sim` 旧入口，作为两条 follow-up issue 追踪。
