# 2026-08-04 修复 issue 213：场景描述超 40 字不再静默截断

## 修改文件

- `src/embodied_agent/ai/client.py`：删除 `analyze_scene` 的 `desc[:40]` 截断，`description` 保留完整文本
- `tests/ai/test_ai_mock.py`：删除旧的 40 字截断断言，新增"超 40 字长描述完整返回"测试
- `tests/ai/test_ai_live.py`：移除 `<= 40` 断言，改为描述非空且不截断
- `docs/design/00-architecture.md`：任务一流程描述同步为"生成场景描述（Prompt 目标 ≤40 字，不做截断）"
- `CONTEXT.md`：新增"播报打断"术语（会话早期写入的分段术语按决策撤销）
- `docs/adr/0007-scene-description-no-truncation.md`：新增 ADR，记录"不截断、整段播报、不做分段"的决策
- issue #213：标题与验收标准更新为新口径

## 功能点

- 模型返回超过 40 字时，场景描述完整保留并交给 TTS 整段播报，不丢字；40 字以内行为不变。
- Prompt 不改（仍要求 ≤40 汉字作为输出目标），仅删除 AI 层的强制截断。

## 决策背景（grilling 会话）

- 原计划按 issue 建议在语音服务层做分段合成；讨论后确认 Piper TTS 本身支持整段合成长文本（任务二复述 90~100 字一直整段播报），分段的主要收益仅是可打断粒度，最终收敛为最小修复：只删截断（详见 ADR 0007）。

## 测试结果

- `uv run pytest tests/ai -q`：31 passed，4 skipped（live 用例需 LM Studio 在线，自动跳过）
- `uv run ruff check src/embodied_agent/ai/client.py tests/ai/test_ai_mock.py tests/ai/test_ai_live.py`：通过

## 遗留问题

- 超长文本整段合成期间（数秒级），停止指令需等合成完成才能掐断播放，与任务二现状一致；如现场出现长播报打断诉求，可基于 ADR 0007 再引入分段方案。