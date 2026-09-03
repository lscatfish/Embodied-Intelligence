# 2026-09-03 W3b-B2f：板跟随锚点修复——恢复板平移跟随能力（#1333）

## 新增/变更功能点

- `agent/tasks/board_follow.py`：`resolve_from_classification` 改名换参为
  `resolve_from_observation(target_color, *, trigger, frame, candidates)`——锚点
  不再消费 SceneClassification，改由私有 `_nearest_anchors(frame)` 无容差就近
  构建（基线每槽取其解释色离先验最近的世界候选）：板整体平移时全部锚点同步
  偏移、最小二乘照常解出 M（消解 B2 已知偏离 2：classify 槽匹配容差 20mm <
  位置触发阈值 25mm，板偏超容差时锚点全空恒中止）；占用槽（CONFIRMED/
  ANOMALOUS 关系）经固连关系取方块标记色候选替代，仅中心不带框角（v2 决议
  §6）；空池槽不进锚点，锚点不足由 estimate_board_transform 判不可重建。
- `agent/workspace.py`：新增公开查询 `instance_color(instance_id)`（登记英文色/
  未登记 None），标记锚点取色消费；登记侧已有 register_instance_color 与
  publish_exploration。
- `agent/tasks/assembly/step.py`：`_locate_tray` 删除 tray_locate 帧的
  `classify_scene_candidates` 调用（归类产物在槽侧无消费方——三信号触发消费
  原始槽观测、锚点归 follower 无容差构建；复检帧的 classify 保留）；触发分支
  改调 `follower.resolve_from_observation(...)`。
- 测试：test_board_follow 锚点用例改写为无容差就近语义（板平移 30mm 锚点六槽
  齐全 + 占用槽标记替代，_RecordingWorkspace 改继承真实 AssemblyWorkspace）；
  test_step_recheck_tiers 的「位置偏离锚点丢失中止」替换为「位置偏离 → FOLLOW
  （放置坐标 = 偏移槽位、补偿记录 M、复检 CONFIRMED）」；特征不足中止用例黄
  候选偏移 30mm→50mm（新口径下 30mm 恰好落在最小二乘摊薄后 20mm 离群阈值的
  浮点边界上，50mm 判定决定性）；test_workspace 补 instance_color 单测。

## 测试结果

- `uv run ruff format src/ tests/`：495 files left unchanged
- `uv run ruff check src/ tests/`：All checks passed
- `uv run pytest tests/embodied_agent/ -q`：1912 passed, 17 skipped（环境在线性守卫；
  含 e2e task1/task2 联动 GPU 组）

## 遗留问题 / 下一步

- 交付报告：`.scratch/reports/w3b-b2f-follow-anchors.md`（含对 B2 报告已知偏离 2
  的消解说明）。
- B2 留给 B3 的扫尾清单不受本批影响（observation_stations 退役、config v1 残留、
  AGENTS.md 全量同步等仍归 B3）。

## 评审修正记录（#1333 双轴评审 P1-1）

- **anomalous 锚点政策修正（4/7 决议 5 执行口径）**：本批初稿把 CONFIRMED/ANOMALOUS
  关系一并当作构型锚点标记色来源，但 v2 决议原文是「已确认方块标记」——anomalous
  语义 =「位置不可信」（`placed_exclusions` 明确把 anomalous 排除在排除集外），
  纳入锚点即政策自相矛盾。修正：`board_follow._nearest_anchors` 与
  `assessment.classify_scene_candidates` 标记路径的生效关系过滤收敛为**仅
  CONFIRMED**——anomalous 槽不再作整板构型锚点、不再被标记解释优先占用，退回该槽
  颜色的裸槽解释。补「anomalous 槽按裸槽解释」的板跟随锚点与归类断言用例。
