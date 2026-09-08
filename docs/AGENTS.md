# docs/ AGENTS.md

项目文档库：设计文档、ADR、开发日志、操作指南、调研与协议权威文档的集中存放地。本文件是导航地图，不是文档全集。

## 子目录地图

| 位置 | 放什么 |
|------|--------|
| `design/` | 模块设计文档（`NN-<模块>.md` 编号系列）+ `coordinate-system.md`（坐标系/角度约定权威）+ 少量非编号专项/评审文档 |
| `adr/` | 架构决策记录（`NNNN-<主题>.md` 顺序编号）：不可逆/重大决策的权威记录，改实现前先查对应 ADR |
| `devlog/` | 开发日志，按月归档（`YYYY-MM/YYYY-MM-DD-<主题>.md`）；写作纪律见根 AGENTS.md「开发日志」 |
| `agents/` | agent 工作流说明（`issue-tracker.md` / `triage-labels.md` / `domain.md`） |
| `calibration/` | 标定操作指南：`correction-chain.md` 误差修正链总览（六层分工/施加顺序/失效链）+ `nine-point-calibration-guide.md` 九点/N 点标定流程 |
| `research/` | 专项方案调研与实测记录（`YYYY-MM-DD-<主题>.md`） |
| `assets/` | 文档配图（`taskbook/`：赛题任务书插图） |
| `archive/` | 已交付/已闭环项目的冻结归档（不改内容；活决策提炼进 `adr/`）：`specs/` 历史 spec、`replay/` 实测数据分析（issue #183/#184）、根下冻结调查记录 |
| 根目录 | 权威协议/基准文档与赛题材料，见下节 |

## 根目录常读文档

- `任务二全流程与误差修正体系.md`：任务二管线与误差修正体系唯一权威基准；devlog/spec 与其冲突以本文为准，本文与代码冲突以代码为准并修订本文。
- `VisionMaster_TCP视觉接口协议.md`：VM TCP 协议权威文档，协议字段以此为准。
- `2026年中国大学生机械工程创新创意大赛具身智能精密装配赛赛题任务书.md`：官方赛题任务书（配图在 `assets/taskbook/`）。
- `2026年中国大学生机械工程创新创意大赛具身智能精密装配赛全国总决赛任务书说明.md`（及同名 .docx）：全国总决赛任务书誊录与适配说明（自 building 分支移入）；「一、誊录/二、差异」保留原文，适配终点与决策路线见「三/四」节（#1806/#1810/#1816）。
- `THIRD_PARTY_LICENSES.md`：第三方许可清单（同步规则见根 AGENTS.md）。

## 关键约定

### 设计文档与代码的关系

- `design/NN-<模块>.md` 与 `src/embodied_agent/<模块>/` 对应；改模块设计时同步更新对应文档。
- 设计文档若已落后于实现，加「实现演进说明」头注标注差异，不要整篇重写。

### 新增文档放哪

- 模块设计 → `design/`（沿用编号系列）；开发记录 → `devlog/`
- 标定/操作流程 → `calibration/`；方案调研 → `research/`；agent 协作流程说明 → `agents/`
- 专项方案/重构计划 → 默认发布 GitHub Issues（见 `agents/issue-tracker.md`），历史 spec 见 `archive/specs/`

## 注意事项

- **禁止虚构**：命令、路径、配置项、协议字段、类名/方法名必须先对照代码或权威文档核实再写。
- 文档语言为简体中文；代码标识符、命令保持原文。
- 文档删除遵循根 AGENTS.md「代码与文档同步」「测试与模块同生共死」规则。
