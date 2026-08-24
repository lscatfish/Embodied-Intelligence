# 2026-08-24 架构总览补写 + 05-speech 旧路径修正（#845 / #861）

## 背景

- **#845**：`docs/design/00-architecture.md` 开头演进说明与正文「配置热更新」等章节描述
  已删除的旧流程，与现状矛盾。处置分两步：删除过时章节已于 13653a23 提交完成
  （206 行 → 53 行，仅保留比赛目标/硬件组成/通信拓扑）；本会话完成「待补」部分——
  按当前代码补写架构总览（分层与模块导航引用各设计文档，不复制细节）与比赛流程简版流程图。
- **#861**：`docs/design/05-speech.md:330` 事故根因段写 `gui/eai_deploy.py`，实际路径
  为 `gui/ops/eai_deploy.py`（缺 `ops/` 段，非 #839 白名单范围当时未动）。本会话一并
  修正（上一条 devlog《2026-08-24-old-path-followups.md》遗留问题中已登记此点）。

## 变更点

### #845 待补：`docs/design/00-architecture.md` 补写两节

- **架构总览**：一句话定位 asyncio 原生 + 服务对象/任务对象架构，分层原则与代码地图
  指向 `src/embodied_agent/AGENTS.md`（不在此复制细节）；附「模块导航」表引用
  01-config ~ 08-gui 六份设计文档，其余子模块（camera/calibration/motion 等）与公共
  骨架（net/health/debug）导航同样指向 `src/embodied_agent/AGENTS.md`。
  注意：设计文档编号实际为 01/03/04/05/06/07/08（无 02），按实际存在文件引用。
- **比赛流程**：任务一（SceneRecognitionTask）/任务二（AssemblyTaskRunner）简版流程图，
  含可选 3 点采样建图 + 板对齐、逐条装配（视觉定位 → 抓取 → 放置）、复位/停止/异常
  可打断回 IDLE，完整编排指向 07-agent.md。

### #861：`docs/design/05-speech.md:330` 一行修正

- `gui/eai_deploy.py` → `gui/ops/eai_deploy.py`（事故根因段的 `_ensure_pc_proxy` 路径）。

## 测试结果

- 纯文档改动，未跑测试套件。
- grep 复核：`05-speech.md` 无 `gui/eai_deploy` 旧路径残留；`00-architecture.md`
  补写内容的文件引用均指向实际存在的设计文档（01/03/04/05/06/07/08）。

## 遗留问题

- 无。