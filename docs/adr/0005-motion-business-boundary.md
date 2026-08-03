# 机械臂运动统一经 motion 业务接口

运动档案必须按稳定业务动作分配；若 `tasks`、`calibration` 或路由直接调用 `RobotService`，会绕过动作登记、配置快照和风险约束。所有生产机械臂运动统一经 `motion` 按流程提供的显式语义接口进入，由 `motion` 解析配置并复用 `RobotService`；非运动读取与 `RobotService` 自身单元测试除外。该集中边界可由架构测试约束，因此拒绝继续分散直调，也不提供接收通用字符串动作 ID 的 `execute` 接口。
