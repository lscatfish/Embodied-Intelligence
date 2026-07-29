# 同色放置后视觉复测误判修复

## 修改文件

- `src/embodied_agent/agent/tasks/assembly_task.py`
- `src/embodied_agent/ai/client.py`
- `src/embodied_agent/ai/prompts.py`
- `tests/agent/test_agent_flow.py`
- `tests/agent/test_core_modules.py`
- `tests/ai/test_ai_mock.py`
- `tests/agent/test_same_color_placement_confirmation_repro.py`
- `docs/design/00-architecture.md`
- `docs/design/03-vision.md`
- `docs/design/06-ai.md`
- `docs/design/07-agent.md`
- 本开发日志

## 新增/变更功能

- 先以严格 `xfail` 最小用例复现：红色方块压住红色托盘后，视觉仍有一个红色候选；任务二把成功放置误判为异常。
- 在 GitHub Issue #85 发布完整设计，明确放置确认采用“已确认 / 异常 / 不可判定”三态语义：
  - 异色放置继续使用目标托盘色消失复测。
  - 同色放置在当前颜色检测信号下记为“不可判定”，机械臂放置命令正常完成后按完成处理，不播报放置异常。
  - 禁止通过提前写入 `WorldState` 让消歧逻辑自证复测成功。
- 在任务二单条装配流程中落地三态确认：
  - 同色放置不调用依赖颜色消失的二值复测，日志标记“同色不可视觉判定”。
  - 异色放置保持既有 `VisionService.confirm_placed()` 接口、观察位移动、成功/异常播报与占用保护语义。
  - 抓取或放置命令抛出异常时，不写入目标托盘占用状态。
- 移除 AI JSON 后处理中的同色过滤，并同步图片解析 Prompt，确保合法同色指令能从任务卡进入任务对象；六色集合之外的颜色仍会被过滤。
- 回归测试覆盖六种中文颜色、英文 `RED`、放置后候选可见/不可见、异色成功/异常及机械臂放置失败。
- 新增同色完整任务二流程测试，验证抓取、放置、占用记录和播报保持完整。
- 同步现役架构、视觉、AI 和 Agent 设计文档；历史归档 spec 保持不改。
- Issue #85 已从 `needs-triage` 切换为 `ready-for-agent`。

## 测试结果

- 红灯：移除 `xfail` 后运行目标用例，旧实现因 `ok is False` 失败。
- `uv run --no-sync pytest tests/agent/test_same_color_placement_confirmation_repro.py -q`：17 项通过。
- `uv run --no-sync pytest tests/agent/test_agent_flow.py -q`：21 项通过。
- 两个文件合并运行：38 项通过。
- 同色完整流程、三态确认、AI 解析与核心回归组合：65 项通过。
- `uv run --no-sync pytest tests/ -q`：631 项通过，8 项跳过，56 条存量 warning。
- `uv run --no-sync mypy src/embodied_agent/agent/tasks/assembly_task.py`：通过。
- AI 客户端目标 mypy 命中存量 OpenAI SDK `messages` 参数类型问题（`_chat` 调用处，非本次改动行），本次未扩大范围修复。
- `uv run --no-sync ruff check src/embodied_agent/agent/tasks/assembly_task.py tests/agent/test_same_color_placement_confirmation_repro.py`：通过。
- `uv run --no-sync ruff check src/ tests/`：通过。

## 遗留问题

- 待执行最终 Standards / Spec 双轴代码审查。
- 真实机械臂/相机环境仍需确认同色放置后的日志、播报与物理行为一致。
- GitHub Issue：#85（正文为完整设计，评论附可复制 pytest 与本日志摘要，标签为 `ready-for-agent`）。
