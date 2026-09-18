# 2026-09-18 双轴评审修复（feat/1849-bj1-e2e，P0=0）

按主代理打回的双轴评审（`.scratch/reviews/feat-1849-bj1-e2e-{spec,standards}.md`）
逐条修复；主代理已裁决的豁免/归属项（Spec P1-2/P2-1/P2-2/P2-3/P2-7）不动代码。

## 修复清单

- **Standards P1-1**：`render/contract.py` `_sample_hsv` 提升公开 `sample_hsv`
  （docstring 标注共享原语），`test_sim_color_standard.py` 删逐字副本改
  `from render.contract import sample_hsv`（单一事实源）。
- **Standards P1-2**：testkit `_BJ1_LAYOUT_FIXTURE_ROOT` 提公开
  `BJ1_LAYOUT_FIXTURE_ROOT`；`test_task2_parsed_flow.py` 删本地推导改 import、
  `test_bj1_layout_rig.py` 换公开名（同一数据锚点单点定义）。
- **Spec P1-1**：新增 `test_judge_actions.py`（纯逻辑，非 GPU，CI 门控同用户
  裁决）——GRIPPED 拒绝与持有中移托盘拒绝实证：真实公开链构造持有
  （`sim_world_testkit._grip_block` 悬停直降 + `world.grip()` 引擎接触吸附，
  非直写 `toolhead.holding`），断言拒绝返回 False + 世界不动 + trace 明确
  rejected 事件。
- **Spec P2-5**：基线可辨实证——同文件假 runner 直驱真 `run_parsed_tasks`
  （无 judge）断言 JSONL 无 judge_move 行、事件序 = 步边界集。
- **Standards P2-1**：函数内 `import traceback` ×4 与 `import hashlib` 上移
  模块顶。
- **Standards P2-2**：6+1/5+1 逐字重复的叠放真值断言块收敛
  `_assert_stack_truth(world, workspace)` helper（断言敏感度不变）。
- **Standards P2-3**：`start_linked_rig` 内 copytree/copyfile 与
  `_dump_outcome_summary` 的 write_text 全部包 `asyncio.to_thread`
  （`_build_waypoints`/`_dump_outcome_summary` 相应改 async）。
- **Standards P2-4**：`test_bj1_layout_rig` 粉/紫 docstring 对齐色卡后新口径
  （已 V 互斥可检、保守未扩抽验）。
- **Standards P2-5**：`judge_actions` 安全校验字符串比较枚举改
  `block.state is BlockState.GRIPPED/IN_SLOT`。
- **Standards P2-6**：`_dump_outcome_summary` 的 `slot_at` 双调改局部变量
  （海象表达式）。
- **Standards P2-7**：标定回放 sweep 循环加对称防御上限
  `_SWEEP_MAX_ROUNDS = 27×2`（超限 raise，失败信号早于墙钟超时）。
- **Standards P2-8**：#1851 双 devlog 合并进
  `2026-09-18-bj1-parsed-flow.md`（附节），原文件留指针。
- **Spec P2-4**：`_SOURCE_OBS_FLANGE` 注释补「runtime 示教值同源快照，重示教
  后须人工同步」提示。
- **Spec P2-6**：detector.py 头注补 RED H(0,10) 与 BROWN H(10,20) 闭区间端点
  H=10 双命中同由六色先入去重消化（文档与行为对齐）。

## 测试结果

- 纯逻辑：`test_judge_actions.py` 3 项 + `test_e2e_trace.py` 3 项全绿（~6s）。
- GPU 定向（e2e 五文件 + vision 定向）：见回报（全绿）。
- ruff：全过。

## 遗留

- 无新增遗留；#1860（归中洗白余量）与工具头相机盒镜面伪候选（1852 报告）
  仍待主代理合并裁决。
