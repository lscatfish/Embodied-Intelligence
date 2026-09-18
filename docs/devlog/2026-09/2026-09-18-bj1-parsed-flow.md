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

---

## 附：#1851 三问题修复轮（2026-09-18 晚，接上节首轮+复验轮）

### 功能点（#1851 本轮定稿方案落地，#1854 修复路径）

1. **主观察位覆盖示教（修前轮问题①②）**：fixture 内把 target_area_obs /
   source_area_obs 两主位重示教到全可见机位（`TARGET_WIDE_POSE` /
   `SOURCE_WIDE_POSE`，示教族姿态，z=0.35）——模拟「现场把主观察位重示教到
   全可见」。生产投影验证：目标区六槽印刷四角+中心全落帧；源区九块顶面
   四角+中心最小余量 505px（断言 ≥300px 写进 test_calibration）。
   实证：前轮 seq=2（row0 同色歧义恢复 tray_pose_uncertain）与 seq=3
   （source 侧橙源块裁切 search_exhausted）随主位全可见直接消失（归 (c)）。
2. **深查双观察点（修前轮问题③的配置维度）**：原 runtime 示教位姿先落两区
   子观察点（生产公开通道 `add_sub_station` 自动命名 target_sub_1/source_sub_1
   + waypoints.set，不手写名/不直改 JSON）再覆盖主位——recovery 深查携带
   两帧检查获得同姿态（同示教族四元数）、横向基线 0.119/0.059m 的第二点
   （CarriedInspectionPolicy 下限 2cm）。接线实证：深查从「无可用双观察点」
   变为真正跑双帧检查。
3. **颜色档案双机位采样（修③上游复检精拍 miss）**：根因提取——复检归中
   机位（相机正对块顶、同高）下块顶落在工具头阴影 + 近距腕灯中，S 随机位
   漂移 ~60-80（紫实测远景 S223 → 归中 S159），单远景样本档案 strict 不中、
   relaxed 下限 s0−40=169 也够不到 →「精拍未检测到目标」归中中止 → released
   相深查 halted。修法：fixture 用生产多采样机制（merge_samples 远景/近景
   混采按样本独立开窗）给九色档案补「归中机位」第二样本（采样轮廓 = 生产
   VirtualCamera 投影的块顶面四角，部署数据生成用世界真值定位采样框）。
   生产余量缺口开 **#1860**（relax S 余量 40 对机位相关漂移不鲁棒，真机
   现场同缺口；六色其余色实测靠余量擦边通过：绿 S≈170 vs 放宽下限 166）。
4. 存量断言 bug 修复（直驱首次走到验收段暴露）：世界真值断言中文键 vs
   BlockColor 英文值（`to_zh`/`to_en().lower()` 口径）；dependency_seq 断言
   层级错配移除（该字段由 orchestrator run 循环补写，直驱不经该层，报告
   契约由 test_finals_assembly 锁定）。

## e2e CI 门控（用户裁决 2026-09-18，同日第二个裁决）

`test_bj1_layout_rig.py` 加模块级 skipif（复用 `webgl_available()` 同源判定）：
#1849 链新增 e2e 包（含 A 层 4 个纯逻辑快测）整体不进 CI，本地全量唯一验收
口径；tests/AGENTS.md skipif 登记表补登。playwright 实为惰性 import（CI import
不崩），门控按用户裁决无条件执行。

## 测试结果

- `test_task2_parsed_flow.py` 四测试全绿：calibration 42.2s setup + 17.6s
  call；6+0 call 14.6s；6+1 call 17.6s；5+1 call 15.2s（单测硬顶 220s 余量充足；
  fixture setup 归第一个消费测试）。
- `test_bj1_layout_rig.py` 7 项本地全绿（A 层 5 + B 层 2，32.5s）。
- 全量：见交付报告（任务 A/B/C 后统一跑）。
- ruff：全过。

## 遗留

- #1860：归中机位洗白 vs 档案 relax 余量 40 的生产鲁棒性缺口（部署侧已用
  多采样桥接，现场操作员无提示——建议裁决放宽余量或标定页引导跨机位采样）。
- 深查备位（原 runtime 示教位姿）对 row1 槽 FOV 裁切：深查第二帧看不到
  row1 落点——本轮实证的复检链已不走深查，但若其他路径深查 row1 落点仍会
  「携带状态无法确认」；现场配置建议备位也保证全板可见（仅横向偏移主位）。
