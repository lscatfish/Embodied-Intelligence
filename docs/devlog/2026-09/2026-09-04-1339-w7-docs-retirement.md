# 2026-09-04 #1339-W7：discover 退役、设计文档收口与验收映射（#1382）

对应 issue #1382（母票 #1339 总决赛施工 W7）。分支 `feat/1339-w7-docs`（基于
`feat/1339-tray-constellation`，含 W1-W6 全部产出）。

## 1. `ObservationExplorer.discover` 整函数退役（W2 评审登记项）

**消费方终验（全仓 grep）**：`discover(` 在 `src/` 无生产调用方——唯一消费
`ObservationExplorer` 的 I/O 入口在 `agent/height/builder.py`（`survey`/
`observe_at_current`/`snapshot`）；`tasks/assembly/step.py` 走
`observe_at_current`；`tasks/assembly/task.py` 走 `bootstrap_tray`。发现新增生产
调用方即停手，本轮未发现 → 按计划删除。

- `src/embodied_agent/agent/observation/explorer.py`：删除 `discover` 方法、
  `_role_failure_count`（仅 discover 消费，grep 确认）、构造参数
  `failure_limit`（唯一消费方 = discover 失败计数，无生产/测试消费方残留）、
  死常量 `_BOOTSTRAP_SLOT_SOURCES`（仅 discover bootstrap 分支消费）；模块
  docstring、类 docstring、`survey`/`observe_at_current`/`invalidate`/
  `_capture_with_recapture`/`_publish_unavailable` 中 discover 引用同步改述
  （survey 与 discover 对照段删除、空帧复拍与无观察点共用说明改为
  survey/bootstrap_tray）。
- `tests/embodied_agent/agent/observation/test_explorer.py`：`TestDiscover` 8 用例
  删除（「测试与模块同生共死」；其中 bootstrap 语义已被 `TestBootstrapTray` 10
  用例覆盖，不重建）；存活方法语义经 `survey` 入口重建——`TestSessionLifecycle`
  （会话重置/snapshot 旧会话 None/capture_at_current 旧会话 ValueError）、
  `TestInvalidate`（区域级失效）、`TestCaptureAtCurrent`（revision 递增，survey
  绑定会话）；`make_rig` 删除 `failure_limit` 参数；顺删随用例失去消费者的
  `write_sites_document`/`json`/`OBSERVATION_SITES_SCHEMA_VERSION`/
  `sub_site_name`/`SIX_TRAY_COLORS`/`WAYPOINT_TARGET_OBS`/`TraySlotObservation`
  导入。
- `tests/embodied_agent/agent/step_testkit.py`：FakeExplorer 删除 `discover`
  覆写与 `discover_calls` 留痕（无测试消费方，grep 确认）；模块/类/docstring
  同步改述。
- `src/embodied_agent/agent/observation/__init__.py`：包 docstring explorer 行
  去掉 discover。
- `src/embodied_agent/agent/AGENTS.md`：explorer.py 条目删除 discover 描述。

**残留登记（白名单外文件，不删）**：`observation/models.py:333`、`tasks/assembly/
task.py:467` 与 `tests/.../test_assembly_step_order.py:92`、
`test_step_recheck_tiers.py:71`、`test_same_color_placement_confirmation_repro.py:72`
共 5 处**注释**提及「explorer.discover 建基线/绑定会话」（非调用方、不影响运行），
属过时注释；#1382 白名单未含这些文件 → 登记为遗留，随后续清理。

## 2. 设计文档收口

- `docs/design/03-vision.md`：新增「托盘构型、槽线证据与同色槽/块消歧（#1339
  总决赛 W1-W4）」节——两层模型表（静态档案 TrayConstellationProfile / 每局动态
  基线 bootstrap_tray+record_tray_baseline）、黑框线三词表语义分层
  （OCCLUSION_EVIDENCE_VOCABULARY、block_occluded 归评估层、OVERRIDABLE_PARAMS
  显式白名单）、`fuse_tray_slots` 公开纯函数（30px 匹配/证据标签/每候选一槽）、
  同色槽/块冲突消歧顺序（黑框单帧即定 → SlotBlockConflict →
  probe_candidate_top 15mm 判别闸 → TRAY_POSE_UNCERTAIN）；文件结构补
  `opencv/tray_lines.py`；对外接口表补观察域评估层行。
- `docs/design/07-agent.md`：「任务二动态编排（现行）」节下新增「托盘构型与
  观察域（#1339 总决赛 W1-W6）」——六槽 bootstrap（单帧 ≥4/重合锚点闸/传播
  补全/安全失败）、无容差板先拟合与 `board_motion_verdict` 统计显著性、三态
  复核表（UNCHANGED/MOVED/INCONSISTENT + W6 消费）、follower 直消费发布分类
  （#1373 终态化）、传播槽消费与同色消歧、高度域聚合与计数（#1369/#1374）。
- 两文档原无「最后更新/相关 issue」头部标记（03-vision 直接起题、07-agent 为
  演进说明块），按仓库惯例不需新增；本批以正文段落形式落 issue 号。

## 3. 验收映射表与 #1351 模板

新建 `docs/devlog/2026-09/2026-09-04-1339-验收映射表.md`：

- 逐票映射表 W1(#1376)/W2(#1377)/W3(#1378)/W4(#1379)/W4h(#1369+#1374)/W5(#1380
  +#1373)/W6(#1381)/leftovers 批/W7(#1382)，每票「功能要点 / 实现落点（src
  file::符号）/ 公开接口测试锚点（tests file::test 名，实测核对）/ 失败原因与
  安全失败 / 证据 / 评审结论 / 遗留（关联 #1383/#1384/#1385/#1351）」；共 9 表。
- 附「#1351 联合验收待填模板（bj1-1 固定布局）」：bj1-1 八场景
  （部分槽/重复锚点/黑框遮挡/全槽占用/板移动/块移动/同色消歧/放置前复核）各
  一行「场景 → 预期 Agent 行为 → 实测输出（留空）→ 结论（留空）」+ 待定闸
  常量清单。按 #1382 决议：联合验收转交 #1351，本票只维护功能映射/日志/证据
  索引，不执行仿真。

## 测试结果

- `uv run ruff format src/ tests/`：通过；
- `uv run ruff check src/ tests/`：全过；
- 触达范围（observation + step 相关）：`uv run pytest tests/embodied_agent/agent/
  observation/ tests/embodied_agent/agent/test_step_recheck_tiers.py
  tests/embodied_agent/agent/test_assembly_step_order.py
  tests/embodied_agent/agent/test_same_color_placement_confirmation_repro.py -q`：
  **247 passed**；
- 全量 `uv run pytest tests/ -v`：见交付前最终验证记录（全绿）。

## 遗留/下一步

- 5 处过时 discover 注释（白名单外文件，见第 1 节残留登记）；
- 验证分支（`feat/1339-w7-docs`）禁 push，交付后合入 feat/1339-tray-constellation
  主线再统一开总 PR。
