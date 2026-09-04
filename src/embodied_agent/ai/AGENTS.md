# src/embodied_agent/ai/ — 大模型客户端与解析

Agent 的大模型接入层：OpenAI 协议客户端（AsyncOpenAI，LM Studio）+ Prompt 模板 + 数据类。
意图识别/场景识别（任务卡一）/装配解析（任务卡二）三路能力。

## 文件词典

- `client.py` — `AIClient`（全异步）：`recognize_intent`/`analyze_scene`/`parse_assembly`/`parse_assembly_text`
  四个业务方法 + 探活/配置热更/close；`parse_assembly_json()` 为装配解析唯一公开解析入口，
  解析细节拆在模块级纯函数（`_extract_assembly_payload`/`_normalize_seq`/`_normalize_target_kind`/
  `_normalize_color`/`_normalize_task_item`/`_build_assembly_result`，无 I/O，AI 原始响应统一落盘）
- `models.py` — 数据类：`IntentResult`/`SceneResult`；任务卡二 `AssemblyTask`（frozen，扁平四字段）/
  `UnresolvedAssemblyStep`（frozen，不可归一步骤）/`AssemblyResult`（解析结果与三计数）/
  `AssemblyRuleProfile`（比赛数量/组合约束配置值对象 + `DEFAULT_ASSEMBLY_RULE_PROFILE` 默认现行赛制）
- `prompts.py` — Prompt 模板集中管理（`INTENT_SYSTEM`/`SCENE_SYSTEM`/`ASSEMBLY_IMAGE_SYSTEM`/`ASSEMBLY_TEXT_SYSTEM`）

## 关键约定（任务卡二，issue #1338）

- **扁平四字段契约**：模型只输出 `tasks` 数组，每步 `seq/block_color/target_kind/target_color`；
  Prompt 不要求实例 ID、坐标、高度、组合统计或嵌套对象
- **`target_kind` 必填**：只接受 `tray`（入托盘槽）/`block`（叠放到承载方块）及 Prompt 规定等价词，
  不做缺省推断；缺失/非法单步进 `UnresolvedAssemblyStep`
- **颜色归一化**：复用 `robot_protocol.colors`（`to_zh`/`VALID_COLORS_ZH`），未知颜色不猜近似，该步进 unresolved
- **序号与计数**：数组顺序即执行顺序；`seq` 缺失/重复/跳号按数组顺序生成规范序号，原值进 `raw_seq` 与 `issues`；
  计数 `card_total`（含 unresolved）/`executable_total`/`unresolved_total`，`total` 仅作兼容别名等价 `card_total`
- **可配置规则 profile（#1368）**：比赛数量/组合约束不写死解析器——`parse_assembly_json(profile=…)` 消费
  `AssemblyRuleProfile`（默认 `DEFAULT_ASSEMBLY_RULE_PROFILE` = 现行赛制 5+1/5+0/6+0）；
  组合校验未命中只追加 `issues` 告警进 `AssemblyResult.rule_profile`/报告，不拒绝、不改计数、不推断目标类型
- **容错**：单步错误不连坐整卡；至少一个完整步骤才部分成功，零完整步骤整体失败；
  旧结构（`tray_tasks`/`stack_tasks`/`groups`/旧两字段任务）整体拒绝，不做语义兼容
- **消费方**：`agent/tasks/assembly/task.py` 消费解析结果；运行时实体绑定（`EntityRef`）与三态收口由 `agent/tasks/assembly/entity.py` + `task.py` 承担（#1338 W2/W3，#1367 已落地）
