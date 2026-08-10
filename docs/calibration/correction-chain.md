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
③工具尖点 t̄ 回退杯尖 XY                                ④PlacementCorrectionStack：
   （杯尖对准视觉目标）                                     手动校正 → 全局补偿 → 托盘补偿
                                                        ⑤板位姿跟随（托盘整体刚体修正）
                                                        ⑥落槽复检测量（measure_placement）
```

## 六层分工

| # | 机制 | 修正的误差 | 权威模块 | 关键 issue |
|---|------|-----------|----------|-----------|
| ① | **Homography N 点标定** | 像素→基坐标平面映射（按观察位/用途/分层） | `vision/opencv/homography.py` + `calibration/homography_catalog.py` | #125、#159、#132 |
| ② | **吸盘垂直度 ΔR** | 吸盘带载倾斜（法兰系常量校正，ΔR = R_nom(rz_确认)⁻¹·R_jog） | `calibration/verticality.py` | #268、#254、#291 |
| ③ | **工具尖点 t̄** | 法兰系→杯尖偏移（多姿态压点最小二乘） | `calibration/tool_tip.py` | #291 |
| ④ | **放置校正（手动 6DOF）** | 末端固定误差（自动抓放→贴近托盘→键盘点动→确认样本） | `calibration/placement.py` + `placement_session.py` | — |
| ④' | **放置补偿经验（自动学习）** | 抓放残差（全局 + 按托盘双层递推；复检块-框相对角定 yaw） | `calibration/compensation*.py` | #265、#268、#308、#310 |
| ⑤ | **板位姿跟随** | 托盘整体位移/旋转（六槽 constellation → 刚体变换 M） | `calibration/board_pose.py` + `agent/tasks/board_follow.py` + `agent/workspace.py` | #273（ADR 0011）、#311 |
| ⑥ | **落槽复检** | 不修正，只裁决（双帧复核 + 最近点 + 槽位容差） | `vision/service.py` 的 `measure_placement` | #310 |

## 施加顺序（唯一权威：`robot/placement_composition.py`）

- **抓取**：垂直度 ΔR 右乘 → 按 `tool_tip` 回退杯尖 XY，使杯尖精确落在视觉目标上（issue #291）。
- **放置**：`PlacementCorrectionStack` 集中施加，顺序为 **垂直度 → 人工校正（6DOF 样本）→ 全局补偿 → 托盘补偿**；调用方不得私改顺序。
- **板位姿跟随**在任务二装配步内由 `BoardPoseFollower.resolve` 单口裁决（继续/中止 + 目标托盘），裁决与提交顺序归 `AssemblyWorkspace`（issue #311）。
- yaw 修正一律**最右乘**（保吸盘轴向），见 `calibration/compensation.py`。角度口径缘由（规范角 [-45°,45°) 消灭正方形 w/h 歧义、学习反馈只用块-框相对角）见 issue #261/#268 与各函数 docstring；实锤实验记录见 `docs/archive/2026-08-05-夹持偏置90度翻转-放置偶发偏差根因猜想.md`。

## 失效链（指纹绑定）

| 变更 | 失效对象 | 后果 |
|------|----------|------|
| 工具刚体变化（换杯/重装吸盘） | t̄（`tool_tip.json`）与 ΔR（`correction.json`）同链失效——ΔR 指纹已并入 t̄ 内容 | 需重做垂直度会话（含尖点阶段） |
| Homography 层变化 | 放置校正样本（标定指纹绑定） | 样本失效需重采 |
| 补偿经验 | schema v4 承载三种指纹语义 + 板位姿锚点；v3 旧经验不清零、开局自举锚点 | 经 `CompensationExperience` 管家窗口提交，持久化失败旧快照继续生效 |

统一原则：**缺什么就诚实地失败，不回退、不近似**——缺标定层抛 `CalibrationNotReadyError`，板位姿不可重建返回 None 并中止该步，复检失败区分「双帧皆空」与「偏离期望槽位 X mm」。

## 标定会话入口（Web GUI）

| 会话 | 页面/服务 | 说明 |
|------|-----------|------|
| Homography N 点 | `/homography`（HomographyView） | 形状 grid3x3/ring8/cross5/grid4x4，anchor+sweep 自动扫点，流程见九点指南 |
| 垂直度 + 尖点 | VerticalityCalibrationService | ΔR 阶段后可选尖点 t̄ 阶段；零自动运动，全人工点动 |
| 放置校正 | PlacementCorrectionService | 自动抓放→键盘六轴点动→确认样本 |
| 放置补偿 | PlacementCompensationService | 学习模式（每块复检出账经验）/验证模式（冻结经验出报告） |

## 相关文档

- 代码文件地图：`src/embodied_agent/calibration/AGENTS.md`
- 放置位姿合成：`src/embodied_agent/robot/AGENTS.md`
- 板位姿裁决归属：`src/embodied_agent/agent/AGENTS.md`
- 坐标系与角度约定（权威）：`docs/design/coordinate-system.md`
