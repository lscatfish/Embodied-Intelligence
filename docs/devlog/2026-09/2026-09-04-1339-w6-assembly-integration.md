# 1339 W6：任务二目标定位、携带复核与托盘状态接入（#1381）

日期：2026-09-04。母票 #1339（总决赛施工），子票 #1381。前置 W1（静态档案）/W2（六槽
bootstrap）/W3（黑框线证据）/W4（同色消歧）/W5（板移动三态）已合入；本票把 W1-W5
能力接入任务二实际抓放链路。

## 变更内容

### step.py：携带复核/承载定位接入 W5 板状态三态复核闸（#1380/#1373）

- 新增私有方法 `_board_recheck_gate(snapshot, *, task)`：消费发布快照分类经
  `assessment.recheck_board_state` 单点判定（消除旧 inconsistent 单刀检查）：
  - UNCHANGED → log `board_recheck_unchanged`，放行复用目标；
  - MOVED → log `board_recheck_moved`（板事件已在观察管线内原子提交，目标取发布
    槽实体天然新位置），放行；
  - INCONSISTENT（矛盾/无拟合）→ log `board_recheck_inconsistent`，返回
    `TRAY_POSE_UNCERTAIN`（abort=UNRECONSTRUCTABLE），矛盾帧不消费任何坐标，保持
    抬升不释放、不进入携带重试循环（立即失败收口）；承载路径调用方按
    `TARGET_UNRESOLVED` 收口不叠放。
  - classification 为 None → RuntimeError（W5 守卫同一口径）。
- `_locate_tray`：原 `classification.status == "inconsistent"` 闸与 None 守卫合并进
  `_board_recheck_gate`；抓取前定位与携带复核共用。
- `_resolve_support_measurement`（support_locate）与 `_reobserve_carried_target`
  承载分支（carried_recheck）：消费发布快照前先过闸，未过 = 承载位置不可信 →
  `TARGET_UNRESOLVED`（不叠放，安全失败）。

### step.py：传播槽消费（目标择主允许 propagated 槽）

- 无 `SlotBlockConflict` 时，择主候选优先取发布分类槽实体（
  `classification.slots`）：direct_line/direct_color/block_marker 直接观测优先、
  propagated 传播补全次之——目标槽全遮挡（无直接观测）但有可靠固连锚点时，无容差
  板先拟合的 propagated 槽即放置目标（遮挡不等于空槽）；分类缺该色（理论不可达，
  六槽完整）回退观测帧路径。
- 既有语义保留：同色多 direct 先验择主/消歧、无先验且候选不唯一 =
  TRAY_POSE_UNCERTAIN（NO_PRIOR）、触发后 follower 单口裁决、W4 冲突多目高度消歧。

### 行为变化（既有测试同步）

- 空帧（零候选，分类无拟合）此前在 `_locate_tray` 报 `TRAY_NOT_FOUND`（播报
  「托盘识别失败」）；经 W6 闸统一为「无拟合 = 板状态不可信」→
  `TRAY_POSE_UNCERTAIN`（播报「托盘位姿不可重建，已跳过，请检查目标区」）——与
  W5 定稿 `recheck_board_state` 的 `test_no_fit_is_inconsistent` 同一判定树，
  保护不消费恒等传播到基线位置的旧坐标。
- 同步测试：`test_step_recheck_tiers.py`（baseline_missing）、
  `test_assembly_step_order.py`（4 处空帧失败码 + 1 处播报文案）、
  `test_agent_flow.py`（test_tray_missing_skipped_before_block_visit 播报文案）。

### 未改动

- entity.py/workspace.py：占用已由 `BlockOnSlotRelation` 派生（`is_tray_occupied`/
  `tray_slot_state` 三态纯派生；ANOMALOUS 仍占槽；遮挡/occluded 不撤销关系），既有
  测试已锁定，不动接口。
- task.py：bootstrap 未 CONFIRMED → 不执行任何抓放（既有闸 + 测试
  `test_bootstrap_failure_writes_failed_report` 已锁定）。
- GUI/i18n：复用既有失败枚举（TRAY_POSE_UNCERTAIN/TARGET_UNRESOLVED），无新键；
  `board_recheck_*` 为 agent 日志事件（日志查看器直接展示），无前端改动。
- 观察域/workspace 一律只消费。

## 测试结果

- 新增 `TestBoardRecheckGate` 4 用例（test_step_recheck_tiers.py）：
  - MOVED 放行且放置坐标 = 新基线位置（10mm 统计显著、低于触发阈值不触发跟随）；
  - INCONSISTENT 矛盾帧 → 保持抬升不释放（无 place）、不消费旧坐标、不重试；
  - 全槽遮挡 → 择主 propagated 槽放置成功（遮挡不等于空槽）；
  - 叠放承载 support_locate 矛盾帧 → TARGET_UNRESOLVED 不叠放。
- 既有全绿：5+0/5+1/6+0 联合场景（test_agent_flow）、复检四档、W4 消歧、叠放关系、
  workspace 原子提交、携带复核按次数重试（CARRIED_CONFIRM_MAX_TRIES）。
- 「板块同时移动（板提交 + 固连块关系转 ANOMALOUS）」由既有
  `test_transition_commit.py`/`test_explorer.py` 端到端锁定（W5 链路），未重复造。
- 交付前全量验证：`uv run pytest tests/ -q`（结果见会话）。

## 遗留

- 板运动判据常量（`SLOT_MATCH_TOLERANCE_M`/板动显著闸等）未校准，待 #1351 实测；
- e2e 联合验收脚本（joint_acceptance_1351.py，需 playwright+Edge+GPU 本机运行）建议
  合入 building 前在本机跑一遍 5+0/5+1/6+0 真机（仿真）联动。
