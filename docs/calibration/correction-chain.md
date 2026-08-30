# 误差修正链总览

> 一句话定位：从「视觉像素」到「最终落点」的全部修正机制的**导航与概念图**——每层修什么误差、何时生效、按什么顺序施加、何时失效。实现细节看各权威模块文档与代码，本文不复述数学。
>
> 九点/N 点标定（Homography）只是链条第一环，操作流程见 [`nine-point-calibration-guide.md`](nine-point-calibration-guide.md)。

## 一图看懂：修正链全貌

```
像素检测 ──①Homography 层──→ 基坐标 (X, Y, angle)
                                 │
        ┌────────────────────────┴────────────────────────┐
        ↓ 抓取                                              ↓ 放置
②垂直度 ΔR 右乘                                          ②垂直度 ΔR 右乘
③抓取 rz 规范角就近对正                                  ④PlacementCorrectionStack：
   + 杯尖偏心回退（双触测量 w，ADR 0023）                   手动校正 → 世界 yaw
                                                            → 工具推压 XY（所有 yaw 之后）
                                                        ⑤板位姿跟随（托盘整体刚体修正）
                                                        ⑥落槽复检测量（measure_placement）
```

## 六层分工

| # | 机制 | 修正的误差 | 权威模块 | 关键 issue |
|---|------|-----------|----------|-----------|
| ① | **Homography N 点标定** | 像素→基坐标平面映射（按观察位/用途/分层） | `vision/opencv/homography.py` + `calibration/homography_catalog.py` | #125、#159、#132 |
| ② | **吸盘垂直度 ΔR** | 吸盘带载倾斜（法兰系常量校正，ΔR = R_nom(rz_确认)⁻¹·R_jog） | `calibration/verticality/math.py` | #268、#254、#291 |
| ③ | **抓取规范角就近对正 + 杯尖偏心回退** | 块源区随机朝向消角（就近对正，行进旋转 ≤45°）；杯尖偏心随抓取 rz 旋转 → 按 [Rz(rz_ref)−Rz(rz_pick)]·w 回退（w 双触测量） | `robot/service.py` + `calibration/tool/math.py`（issue #735 拆独立工具标定模块） | #268、#658（ADR 0023、0028；#648 锁 rz 已现场证伪推翻） |
| ④ | **放置校正（手动 6DOF）** | 末端固定误差（自动抓放→贴近托盘→键盘点动→确认样本） | `calibration/placement/correction.py` + `calibration/placement/session.py` | — |
| ④' | **放置补偿经验（自动学习）** | 抓放块-框相对角 yaw；共享工具朝向系推压向量；学习入账经三道几何污染闸门（几何疑似整体拒学/守卫基准观测优先重建/自适应幅值门，ADR 0020） | `calibration/compensation*.py` | #265、#268、#308、#310、#328、#547 |
| ⑤ | **板位姿跟随** | 托盘整体位移/旋转（六槽 constellation → 刚体变换 M） | `calibration/board/pose.py` + `agent/tasks/board_follow.py` + `agent/workspace.py` | #273（ADR 0011）、#311 |
| ⑥ | **落槽复检** | 不修正，只裁决（双帧复核 + 最近点 + 槽位容差） | `vision/service.py` 的 `measure_placement` | #310 |

## 施加顺序（唯一权威：`robot/placement/composition.py`）

- **抓取**：rz = 规范角就近对正到当前法兰 rz（#268；#658 恢复，ADR 0023）→ 垂直度 ΔR 右乘 → 杯尖偏心回退 [Rz(rz_ref)−Rz(rz_pick)]·w（w 由双触测量，rz_ref=拍照位姿 rz；rz_pick=rz_ref 时回退恒零，anchor 吸收语义保持）。
- **放置**：`PlacementCorrectionStack` 集中施加，顺序为 **垂直度 → 人工校正（6DOF 样本）→ 世界 yaw（全局/托盘/板安全角）→ 工具推压 XY**；工具推压 XY 读取所有 yaw 完成后的最终四元数，再按工具 X 轴水平投影朝向转到世界系。生产组合根通过 `correction_snapshot()` 注入共享工具向量。
- **板位姿跟随**在任务二装配步内由 `BoardPoseFollower.resolve` 单口裁决（继续/中止 + 目标托盘），裁决与提交顺序归 `AssemblyWorkspace`（issue #311）。
- 垂直度 `ΔR` 与人工 `ΔT` 属于法兰局部修正，使用右乘；自动/板跟随 yaw 属于世界系角度，必须绕世界 Z **左乘**。旧法兰局部最右乘在朝下姿态会反号并导致反馈发散。角度口径缘由（规范角 [-45°,45°) 消灭正方形 w/h 歧义、学习反馈只用块-框相对角）见 issue #261/#268/#272 与各函数 docstring。

## 失效链（指纹绑定）

| 变更 | 失效对象 | 后果 |
|------|----------|------|
| 工具刚体变化（换杯/重装吸盘） | ΔR（`correction.json`）失效；杯尖偏心 w 独立指纹（失效链第三键 `cup_eccentricity`，ADR 0028）——换杯后重测双触（不重测则置零回退，退化为纯就近对正；相机模型重标不再连带作废 w） | 需重做垂直度会话；重测杯尖偏心（`calibration/tool/`） |
| Homography 层变化 | 放置校正样本（标定指纹绑定） | 样本失效需重采 |
| 补偿经验 | schema v8；仅支持 v8，旧版本（v1-v7）兼容已删除（issue #569），非 v8 文件加载即报错；承载独立 yaw、共享工具推压向量、三种指纹语义与板位姿锚点 | 经 `CompensationExperience` 管家窗口提交，持久化失败旧快照继续生效 |

失效语义（issue #659）：指纹失配的经验不是「沉睡待复活」——首笔入账时按作废处理，旧估计/锚点/板 yaw 偏移清零再绑定新指纹（现场实锤：旧值曾随会话检查点原样重绑，幻影修正 −17.67° 施加整轮放置）。

统一原则：**缺什么就诚实地失败，不回退、不近似**——缺标定层抛 `CalibrationNotReadyError`，板位姿不可重建返回 None 并中止该步，复检失败区分「双帧皆空」与「偏离期望槽位 X mm」。

## 标定会话入口（Web GUI）

| 会话 | 页面/服务 | 说明 |
|------|-----------|------|
| Homography N 点 | `/homography`（HomographyView） | 形状 grid3x3/ring8/cross5/grid4x4，anchor+sweep 自动扫点，流程见九点指南 |
| 垂直度 | VerticalityCalibrationService | 仅 ΔR 阶段（尖点 t̄ 阶段已随 #648 下线）；零自动运动，全人工点动 |
| 工具标定（杯尖偏心） | `/tool-calibration`（ToolCalibView） | 双触测量 w（issue #735，ADR 0028），独立落 `calibration/tool/` store |
| 放置校正 | PlacementCorrectionService | 自动抓放→键盘六轴点动→确认样本 |
| 放置补偿 | PlacementCompensationService | 学习模式（每块复检出账经验）/验证模式（冻结经验出报告） |

## 相关文档

- 代码文件地图：`src/embodied_agent/calibration/AGENTS.md`
- 放置位姿合成：`src/embodied_agent/robot/AGENTS.md`
- 板位姿裁决归属：`src/embodied_agent/agent/AGENTS.md`
- 坐标系与角度约定（权威）：`docs/design/coordinate-system.md`
- 工具推压与 yaw 领域模型：[`docs/design/10-tool-push-heading-compensation.md`](../design/10-tool-push-heading-compensation.md)
- 补偿学习几何污染三道闸决策：[`docs/adr/0020-compensation-outlier-gates.md`](../adr/0020-compensation-outlier-gates.md)
