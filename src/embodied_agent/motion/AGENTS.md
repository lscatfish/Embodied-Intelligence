# motion/ — 运动模块

一句话定位：运动动作目录与配置快照（configuration）+ 配置快照到流程语义对象的组合（executor）+ 各业务流程的运动语义实现（flows/）。任务对象不读动作 ID，只调用 flow 的业务语义方法。

## 文件地图

- `configuration.py` — 36 项运动动作目录、档案分配不可变快照、超档确认与原子持久化；由 `MotionManager` 与六类 flow 接入全部生产运动边界
- `executor.py` — 运动配置快照到流程语义对象的组合入口
- `flows/base.py` — flow 基类（业务语义方法与运动语义、点位缺失恢复的统一骨架）
- `flows/task1.py` / `flows/task2.py` — 任务一/任务二的流程绑定运动语义对象（`Task1Motion`/`Task2Motion`，任务启动时创建一次，冻结本轮配置快照）
- `flows/placement.py` — 放置校正/补偿会话的运动语义
- `optical_centering.py` — 光心归中原子能力（issue #670 期 2，插拔模块清单 2.1）：纯函数 `centered_capture_pose`（有模型用 `GlobalCameraModel.optical_footprint_xy` 光轴落点、无模型走机械偏移 fallback，只改 xy 一步到位）+ 服务对象 `OpticalCentering.reobserve_centered`（粗拍定位 → 移位对光心 → 精拍复测，detect/move/model_provider 全注入，零/多目标与无模型显式报错不兜底）——期 2 只落地+单测，任务 2 接入在期 5（#673）
- `flows/homography.py` — 标定扫点的运动语义（`return_to_base` 回扫点基准位姿：issue #670 期 2 归中后基准 = 归中观察位而非示教观察位，沿用回基准动作档案）
- `flows/manual.py` — 手动/点动路径的运动语义；模块级纯函数 `jog_step_deltas`（axis/direction/步长 → 平移增量米或旋转增量弧度）是单步点动映射的唯一实现，统一端点 `/api/motion/jog` 与旧 `/api/debug/arm/jog`（4c 删除）共用（issue #667 期 4a）
- `flows/recovery.py` — 停止、复位与异常恢复的运动语义

## 关键约定

- **任务对象边界**：任务对象不读取动作 ID、档案分配或配置 `revision`，只调用具体 flow 的业务语义方法；停止/复位/异常恢复一律经 `recovery()`（详见 [`../agent/AGENTS.md`](../agent/AGENTS.md) 运动配置快照与严格边界）。
- **场合→动作的分工（#372 评审结论，防重复提议）**：「场合→动作」的选择（正式步/复检/建档/搜索各走对应 action）归属 agent 层，是有意分工；motion 层只管动作语义与档案，不建议下沉。
- **动作目录变更**：新增/改动作只动 `configuration.py` 的目录与档案分配，flow 与页面经快照消费；超档（超过默认挡位）需要确认流程，不得绕过。
- **运动日志**：motion/flows 的执行日志按 issue #224 最小运动日志规格输出结构化 JSON（流程、业务操作、动作 ID、实际档案、配置 revision、超限状态），复用 `AgentLogger.log`，不套用 `@logged` 装饰器（见 [`../AGENTS.md`](../AGENTS.md) 中 `logging_utils.py` 说明）。
