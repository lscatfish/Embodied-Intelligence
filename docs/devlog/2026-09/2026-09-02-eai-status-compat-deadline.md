# 2026-09-02 删除 /eai_box/status 旧裸输出兼容分支（issue #1067）

分支：`fix/1067-eai-status-compat-deadline`

## 背景与核实结论

issue #1067（扫描存疑）指出 `src/embodied_agent/gui/api/eai.py::eai_box_status`
内嵌「兼容旧测试替身及旧 SSH 输出」的 legacy 解析分支（269-273 行 + 279/290 行
`(legacy_status)` 消息拼装），未声明删除时限，违反根 AGENTS.md「少兼容」强制规则。

独立核实结果：

- **原票「SSH banner 污染 → 标记丢失 → 静默走 legacy 误判」失败链不成立**：
  `_parse_service_states` 逐行匹配标记表，banner/motd 等非标记行被跳过，只污染
  `detail` 字段，不使目标包 `active` 变 None，不触发 legacy 分支。
- **legacy 分支真实消费方仅有旧测试**：真实探针 `_service_state_probe()` 无条件回显
  标记，`/eai_box/status|start|stop` 全部走标记探针，正常链路 `selected_active` 只取
  True/False，None 仅出现在输出被截断/替换的异常态；前端 `api.js::eaiBoxStatus` +
  `EaiBoxPanel.vue::consumeServiceResult` 只消费 `ok/msg/services/waiting_pc_speech`，
  不消费任何 legacy 字段；`deploy/`（bridge_dist/speech_dist 盒端包）非本端点消费方。
- 唯一锁定该分支的是 issue #122 时期写的 3 个裸输出测试（`test_status_waiting_pc_speech` /
  `test_status_abnormal_when_pc_speech_running` / `test_status_running`），属
  「测试与模块同生共死」规则点名的「替换实现时锁旧实现内部细节的测试未迁移」情形。

## 决策

按证据（无真实消费方，仅旧测试锁定）+ 根 AGENTS.md「少兼容」优先删除 +「禁止层层
兜底」（legacy 分支静默隐藏探针异常）→ **直接删除兼容分支，迁移旧测试**，不补删除时限
（无兼容期，参考 #672 裁决 2 先例；对照 camera/store.py #818「补时限」先例适用于确有
旧数据消费方的场景）。

## 修改点

### A. `src/embodied_agent/gui/api/eai.py::eai_box_status`

- 删除 269-273 行 legacy 解析分支（`legacy_status` 变量 + `== "active"` 布尔兜底）。
- 删除 279/290 行 `(legacy_status)` 消息拼装，speech 与 bridge（PC 语音在跑）非 active
  时 msg 统一为 `未运行`。
- `selected_active is None`（真实探针下等价于远端输出异常）不再静默当布尔，显式返回
  `msg: "探测输出未返回状态标记，无法确认服务状态"` 并原样带 `detail`（错误该抛就抛）。

### B. `tests/embodied_agent/gui/test_routes.py::TestEaiBoxStatusRoute`

- 3 个裸输出测试迁移为带标记输出（`__EAI_BRIDGE_ACTIVE__` 等），去掉对 legacy_status 的依赖；
  `test_status_abnormal_when_pc_speech_running` 断言 `msg == "未运行"`（原断言 `"activating" in msg`）。
- 新增 `test_status_marker_missing_is_explicit_anomaly`：喂裸输出 `"activating\n"` 断言
  返回「未返回状态标记」且 `detail` 原样透传，锁住「缺标记 = 显式异常」新行为。

## 测试结果

- `uv run pytest tests/embodied_agent/gui/ -q` -> **334 passed**（含 TestEaiBoxStatusRoute 6 条）。
- CI 等效门禁（python job）全绿，见 PR 正文。

## 遗留 / 不做

- 前端契约不变（`ok/msg/services/waiting_pc_speech` 字段仍在），无需动 `frontend/`，
  亦无需重建 dist。
- `gui/AGENTS.md` 的 status 契约描述未提 legacy，无需改动。
