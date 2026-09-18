# 2026-09-18 已解析任务直入任务二抓放 E2E（#1851，6+0/6+1/5+1）

## 功能点

- **测试**（`test_task2_parsed_flow.py`）：session 级 fixture 链（loop_scope=session
  统一事件循环）+ E2E 直驱 `AssemblyTaskRunner.execute_one`（测试侧
  `run_parsed_tasks` 编排：清局 → 逐条执行收集 StepOutcome）；三组固定数据
  （SIX_PLUS_ZERO/SIX_PLUS_ONE/FIVE_PLUS_ONE，issue 定稿逐字照抄）；四测试
  （标定基线断言 / 6+0 全入槽 / 6+1 叠放 / 5+1 叠放）；四件套（StepOutcome 序列 +
  summarize_steps + 视觉证据路径 + SimWorld 真值）序列化落 `scene_*/outcome_summary.json`。
- **双 rig 架构**（实测约束驱动）：#1850 口径 apply_layout 块集一致性校验——六块
  标定世界无法原地切九块布局、SimWorld 无块集切换公开接口。阶段 1 bj1 rig 标定
  （用毕即关）→ 阶段 2 bj1-3 rig 启动后标定产物文件移植（copy + backend.reload，
  全公开接口，移植指纹断言）。
- **登记**：tests/AGENTS.md 共享 testkit 清单补登 trace_recorder（#1853 遗留缺口，
  本批准入）；e2e AGENTS.md 新测试词条。

## 实测发现（详见 #1851 交付报告）

1. **session async fixture 事件循环陷阱**：session fixture 默认 function loop——
   第一个测试后服务端 task/Announcer 队列绑死旧循环（连接失败进断路器冷却 +
   Queue bound to different event loop）。修正：fixture 与测试统一
   `loop_scope="session"`。
2. **【主结果】target_area_obs 对托盘 row1 三槽 FOV 覆盖不足（#1854 同族真机示教
   缺口，target 侧）**：三场景实测 seq=2 tray_pose_uncertain、seq=3/4/6
   tray_not_found（6+1 另 seq=7 blocked support_unconfirmed——依赖阻断语义正确）。
   像素级证据（seq=4 目标区帧）：红/橙/黄槽（row0）质心 v≈1114~1176 帧中部可检出；
   蓝/紫槽（row1）质心 v≈1936/1996 贴帧底缘（帧高 2048）印刷被裁切检出失败；
   绿槽（row1 角）完全出帧 0 px。视觉搜索遍历目标区站位（仅 target_area_obs 一个）
   仍缺。按主代理口径**如实失败不改数据表**，裁决权在主代理（建议开 issue：真机
   target_area_obs 示教位 v 向覆盖修教，或生产序列增加目标区搜索站位）。
3. **#1854 source 侧风险未触发**：seq=2 绿源块（source_area_obs 裁切）本轮失败
   优先发生在目标槽侧（tray_pose_uncertain）；橙源块 seq=3 的 skipped 同因目标
   蓝槽（源块搜索在目标失败前未到）。source 侧风险仍未被正面验证。

## 测试结果

- `test_task2_parsed_flow.py`：**1 passed, 3 failed**（61.9s 总墙钟：setup ~35s——
  rig1 标定 29.8s + rig2 启动移植；test1 ~1s；三场景各 ~8s——skipped 步快速失败）。
  seq=1 红→黄、seq=5 黄→橙两步 completed（抓放置放链路、真实模型解算、归中双拍
  在 BJ1 场景下端到端可用性已实证）。
- 全量：见交付报告（含 3 failed 的如实记录）。

## 遗留问题

- 三场景红 = 真机示教位 FOV 覆盖问题（非测试/生产代码缺陷），等主代理裁决
  （issue + 修示教或加搜索站位）；修教后三场景预期转绿（断言完整未降）。

## 复验裁决落地（同日第二笔提交，#1851 打回补齐）

- **裁决**（依据 #1854 评论
  https://github.com/lscatfish/Embodied-Intelligence/issues/1854#issuecomment-5725878505）：
  测试侧补目标区观测站位 = 现场部署参数补齐（非修几何），真机 row1 可见性归
  #1854/#1825。
- **落地**：①wide 站位 target_sub_1（`add_sub_station` 生产公开通道自动命名；
  法兰 (−0.207, −0.074, 0.35) 示教族姿态，光心正对板心；六槽印刷投影验算
  u∈[688,2386]/v∈[467,1567]，余量 686/467px，首测试投影断言锁死 + 实拍帧像素
  验证六槽 54k~66k px 完整可见）；②开局建图步（run_parsed_tasks 显式补
  start() 前置——直驱跳过导致 tray_constellation 空，row1 色搜索恢复恒
  NO_PRIOR；站位注入 wide）；③颜色档案（建图只采纳有档案的颜色——fixture 从
  wide 真实帧经生产 sample_color_region 采样，owner=target_area_obs）；
  ④AssemblyWorkspace 接 log（board_follow 裁决日志可诊断）；⑤halt 异常诊断段。
- **效果**：seq=1/4/5 completed、row1 三槽（蓝/紫/绿）视觉搜索闭环实证
  （search_found target_sub_1 + board_follow_resolve 裁决通过）。
- **仍 3 failed（三个独立问题，如实留档待裁决，断言未降）**：
  ①seq=2 row0 目标槽 + 同色块已放置：首拍消歧失败进搜索，搜索首站
  target_area_obs 命中即早停（visual_search `_POOL_READY_COUNT=3`），row0 三槽
  共线 → estimate_board_transform 不可重建 → tray_pose_uncertain——生产恢复链
  与部分可见首站的组合缺陷（src 层，测试侧无注入点；真机全板可见首站不触发，
  #1854 修教后自动缓解）；②seq=3 #1854 source 侧橙源块裁切正式触发（源区
  单站位 search_exhausted——主代理预警的 source 侧风险坐实）；③seq=6 紫块
  抓取序列异常深查「携带状态无法确认」halted（独立问题，需复检帧进一步诊断）。
- 测试结果：1 passed, 3 failed（~75s 总墙钟）。
