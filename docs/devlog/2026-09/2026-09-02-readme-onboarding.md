# 2026-09-02 README 补全为完整 onboarding

## 背景

根 README.md 长期只有一句话简介 + 仓库体积说明 + License，缺少目录结构与上手引导，访客落在 GitHub 主页无法理解仓库组织。目标：补全为面向人类的 onboarding README，同时与 AGENTS.md 划定边界避免双份漂移。

## 变更内容

- README.md 重写为完整 onboarding，新增章节：
  - 「项目概览」：赛事定位（2026 精密装配赛）、运行形态（真机 AUBO + EAI_BOX / 内置仿真器）、运行流程（语音唤醒→任务卡识别→解析→装配→播报）、任务一场景识别 / 任务二智能装配、仓库组成、技术栈
  - 「核心能力」：语音交互 / 视觉识别 / 全自动装配 / 仿真器 / 控制台 GUI
  - 「项目结构」：顶层目录表（onboarding 快照），标注**定期刷新**、日常变更以 AGENTS.md 为真相源
  - 「快速开始」：uv 全 extras 同步 → embodied-agent / embodied-sim → pytest
  - 「文档导航」「开发约定」：指向 CONTEXT.md / docs / 各子目录 AGENTS.md
  - 原「仓库体积说明」从首屏挪至文末「附注」；License 保留
- AGENTS.md「根目录速查」**保留不动**：维护策略为 AGENTS.md 每次改动维护（操作真相源）、README 多次提交后定期刷新（onboarding 快照），两表按此策略共存，不做删除/指针化

## 测试结果

- 纯文档改动，无代码变更；README 内相对链接已逐一核对目标存在（各子目录 AGENTS.md / README、任务书 md、CONTEXT.md、CHANGELOG.md）
- 未跑 pytest（无代码改动，交 CI 兜底）

## 遗留 / 下一步

- 后续对项目结构有增删时，按既定策略：AGENTS.md 即时更新，README「项目结构」随批量提交周期性刷新即可
