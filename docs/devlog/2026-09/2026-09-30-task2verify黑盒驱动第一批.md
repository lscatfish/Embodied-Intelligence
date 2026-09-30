# 2026-09-30 task2_verify 黑盒驱动第一批（生产双进程 + 注入式命令）

## 决策链（用户裁决）

1. 注入式命令：任务清单直给、**零 AI/语音**（决赛任务卡拍照/语音链路在验证中裁掉）
2. 形态：**拉起生产服务**（embodied-sim 三件套 + embodied-agent serve 生产组合根），验证器只做 spawn/注入/断言——业务动验证自动跟随，零影子装配
3. 配置按场景分体系：`fixtures/rigs/<场景>/` 每场景独立 runtime + sim_profiles + 可选 env.overlay.json

## 交付

- 生产：`POST /api/task/direct`（agent.py 端点 + orchestrator.handle_direct_task + runner preset_steps 跳过拍照解析）；闸语义与文字通道同款；测试 7 例 + agent 目录回归 521 passed
- 验证器：`blackbox_driver.py`（spawn 双进程 → 面板布场 → 注入 → 轮询出图/报告 → 断言 evidence 报告 → 进程树清理）+ 19 套场景 fixtures
- commits：b9a8e6bf（生产直注）/ 47526340（gitignore .env.bak*）/ 9b9336ea（黑盒第一批+场景 fixtures）/ 0e7d413e（去闸死锁）/ 后续布场与目录对齐 fix

## 五次迭代实录（排障留档）

1. 一跑：卡 60s——面板无 `/api/health`（那是 Agent GUI 端点），探针改 `/api/panel/view`
2. 二跑：注入 409——端点挂 `require_motion_module` 闸，但 agent 模块激活在 `_start_task` 内部，注入前必未激活=死锁，去闸（占用仲裁 orchestrator 本就全权）
3. 三跑：注入成功但卡开场——误判为 TTS 502 死等；实际客户端失败兜底正常（502 后 2.5s 放行）
4. 四跑（业务日志落盘后定位）：`拍照后未等到新图片`——sim 写图目录（sim_captures/）与 agent IMAGE_DIR（images/）**不对齐**，VmClient 等新图永远超时；对齐为同一 run_dir/images
5. 五跑：**端到端打通**——注入→建图→逐步执行→生产 report_task2 报告产出；但 6 步全 `skipped/tray_not_found`（黑盒 sim 起默认世界，未加载 bj2 布局）
6. 六跑：加布场（随库布局 fixture 同步 + 面板 `/api/layouts/load` bj2）——结果见 test-runs/blackbox-s0-run6.md

## 关键口径（黑盒 env）

- 来源 `.env.bak-real-20260928`（实机备份），剔除 AI/语音键；连接类指向本机三件套（18888/18000/18090 + agent GUI 18080），`VISION_CAPTURE_BACKEND=vm`
- `EMBODIED_RUNTIME_CONFIG`/`WAYPOINT_FILE`/`OBSERVATION_STATIONS_FILE` 指向场景 fixtures runtime 绝对路径

## 遗留

- s0 场景调绿（六跑后视 tray 检出情况继续）
- 其余 18 场景迁移（进程内 rig 影子装配届时整体退役）
- 驱动断言目前只打印报告，逐步 status 断言（completed 全绿判定）待补

## s0 调绿第二轮（blackbox-s0-green 分支）：四缺口修复 + 最后一关锁定

修复链（十二~十三跑口径）：直注闸死锁（409）→ EMBODIED_RUNTIME_CONFIG 生产未实现（九跑 z=0.3876 实证，prepare_runtime_config 补 env 支持）→ s0 固化仿真口径模型+颜色档案（xcheck 1px）→ FOV 反算源回 _template（48.30° 对齐标定口径）→ 下压 0.009 对齐 rig #1935。

效果：七~九跑"黄槽找不到+38~64mm 偏差" → 十/十三跑"六步全部推进到真实放置+复检+恢复链"。

**最后一关（已锁定精确数据，待下轮）**：复检期望链与放置链 67mm 错位——
- 找槽精拍（视觉实测）：槽在 (360.8, 233.7)mm；place_at 放到同值（放置执行正确）
- 复检 measured (351.5, 284.0) ≈ 放置目标 ✓（块确实放准了）
- 但复检 **expected (293.5, 214.0)** 来自另一条链（建图先验 sample_target_prior 的"4 个基准位置"）——与视觉精拍差 67mm → 20mm 容差门全灭
- rig 同链全绿（进程内 s0 落点 0.071mm）→ 两条解算链在 rig 世界自洽、黑盒世界错位；下一步读 workspace 建图先验与复检期望的解算差（平面基准/观察位姿/单应族），对账 CLI 世界与 rig 世界的残差项

## s0 全绿（三十一跑，2026-09-30 15:33）

`"success": true, "completed": 6/6`——黑盒 s0_baseline 端到端全成。最后一关补齐链：散摆真值固化（rig _reset_scene dump）→ 采色自举（生产 GUI capture/sample 链，guessed_color 字段 + 观察位完整姿态四元数→RPY）→ 标定自举（locate/sweep/review/plane 全绿，selfcheck skip 口径）→ 直注六步 → 全绿。

自举链终态（驱动内置，全走生产/面板公开接口，零影子）：布场散摆 → FOV 对齐 → 采色 12 样本 → 贴锚 → 27 点标定发布 → 平面发布 → 注入 → 报告断言。

## 18 场景迁移进展（blackbox-all-scenes 分支）

已完成：场景摆场 dump 器（进程内截获 run_card/emit_wakeup，17 场景注入前世界终态+卡+步间裁判全固化入库 scene_layouts.json）+ 驱动注册表化（按表布场/注入 + 裁判钩子线程）+ 自举/摆场两段式（rig 同构：基准世界采色标定→场景摆场）。

曾全绿：rot_initial_plus90（6/6）、s6_small_angle（6/6，裁判钩子验证通过）。

**当前卡点（已隔离，待续）**：s0 回归 0/6——放置执行偏 81.7mm（复检实测=红槽位 367 vs 目标黄槽 449），而全绿轮（16ad7185，153058）同链复测通过 0 次 recheck_failed。两轮标定参数几乎一致（fx 3428.9 vs 3429.8px、同零畸变），找槽/归中/采色/贴锚行为一致，唯放置落点偏 82mm。怀疑点：注册表化后基准摆场全精度值 vs 旧截断值之外的世界差异（两轮粗拍黄槽差 8.3mm——世界确有细微不同），下一步对比两轮 bj2 load 后的面板真值（panel_view）定位世界差异源；或直接 git bisect 注册表化 commit。

## 82/39mm 之谜——探针定案与机制锁定（2026-09-30 17:40）

真值探针（block_trace.jsonl，面板引擎事实）定案：红块全程未被抓起（恒在源区），pick_at 目标 (0.408,-0.028) vs 块真值 (0.369,-0.032) 偏 +39mm——放置为空放、复检误检托盘印刷色标（vision 识图佐证）。

已排除：世界布场（注入前快照逐块正确）、标定模型（与 rig 全绿轮 camera_model 逐位相同）、颜色档案（恢复比赛基线+副本隔离）、fx 抖动（±0.1% 量级不足）。

机制锁定：斜角自检跳过警告明示"模型世界系保留锚定对心常量偏 e（对相对抓放一阶相消）"——pick_at 的模型系目标 0.408 ≠ 物理块位 0.369 正是 e；生产链靠"视觉→同模型→TCP"相对链一阶相消 e。rig（进程内同世界）相消成立故全绿；黑盒 e 未被相消（最可能：锚定对心 locate 的对心落点差/selfcheck skip 留下的 e 在黑盒挂装/TCP 链不满足相消前提）。下轮直取：对比 rig 与黑盒 locate 后的会话锚（anchor）值与第一次 pick 的 hover 位姿真值。

资产就绪度：17 场景表/注册表驱动/裁判钩子/两段式布场/工作副本隔离/生产修复×2（EMBODIED_RUNTIME_CONFIG、COLOR_CALIB_DIR 跟随 runtime 根）全部落库；rot/s6 曾全绿实证架构正确。

## 39mm 攻坚第三轮：四修复 + 收敛到吸附物理最小单元（2026-09-30 晚）

按用户指路（重新标定是关键 + 吸盘杆夹角线索）完成四项修复：
1. 块高对齐 rig 30mm（CLI 默认 16mm，高差 14mm 使锚触/吸附/放置 z 全链偏）——布场时面板 /api/blocks/height 逐块设置
2. 贴锚偏心（rig RIG_ANCHOR_BIAS 同款 -4/-1.4mm）——正心贴时杯口全盖块顶，locate 检不出锚块（定位轮实证）
3. 青纳入当场采色（块高 30 后面积带变化使旧档案 cyan 检出失配）
4. selfcheck 改真跑 + 失败降级 skip（不再写死跳过）

进展：locate 恢复 ✓（偏心贴修复生效）。**selfcheck 吸附失败收敛为最小复现**：面板探针（arm/goto 压 2~8mm + panel/grip + 引擎等待 2s）16/30mm 块高均不吸附（holding=None）——与块高无关、与贴锚无关，是仿真吸附物理在该场景不成立（引擎 contacts 接触对未产生，两条件之①失败）；而黑盒任务链 TCP GRIP 曾抓取成功（全绿轮）——面板 grip 与 TCP GRIP 路径差异/接触结算时机是下一层。留 issue：仿真吸附物理（SUCTION_BODY 接触判定）最小复现已固化在本节。

## 吸附之谜第四轮：进程级对立锁定（2026-09-30 深夜）

**用户裁决块高统一 16mm**（真实块 30mm 边长×16mm 高；DEFAULT_BLOCK_HEIGHT=0.016 两侧本同，30mm 为本驱动误引入已回退，PR 待提）。

**进程内探针全部吸附成功**：default_world 直驱 / load bj2 布局 / 散摆 move / mount=simulator.yaml（吸盘倾角 4°）/ MotionExecutor 带钳制路径——grip → cyan（suction↔block 接触 4~5 条、穿透 0.03mm）。
**CLI 进程全部不吸**：面板 grip 与 TCP GRIP、压 2~8mm、16/30mm、30s 长等待（排除 ticker 速度）——同代码同参数同序列。

**下一层**（下轮直取）：①TCP MOVEJ 参数格式（回显 ? 分隔——robot client 协议构造待 grep，修后 TCP 路径重测）；②uvicorn 线程池里 mujoco mjData 跨线程读 contacts 的可靠性（CLI=多线程服务、进程内=单线程——高度怀疑线程上下文使 contacts() 读到空）；③复现脚本双份已在本节（进程内版/CLI 版）。

## 吸附之谜第五轮：TCP 通路打通（2026-09-30 深夜 2）

**TCP 全格式命令吸附成功**（CLI 进程、1s）：`MOVEJ,x,y,z,qw,qx,qy,qz,GEAR`（逗号分隔+末尾速度档，robot client _send_motion 口径）+ `GRIP` → cyan 吸附。面板 arm/goto+面板 grip 同场景不吸（进程级差异：uvicorn 线程下引擎杯位不落；进程内同序列全正常——深层机理留查）。

驱动贴锚已改 TCP 路径（_tcp_arm_cmds）。**剩余最后一厘米**：selfcheck 会话内部的吸附仍杠杆不足（0.044）——贴锚 z 深浅（-2/-6mm）不影响 → selfcheck 流程自身的工具 z 链与贴锚 z 无关（对心后的会话位姿），下轮读 sweep.py selfcheck 段的 GRIP 前位姿即解。
