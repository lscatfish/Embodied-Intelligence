# tests/embodied_agent/e2e/ — 端到端联动测试：真实服务对象 ↔ 仿真双服务端全栈（L2）

L2 集成层：真实 RobotClient/VmClient/RobotService/VisionService/WaypointManager 接仿真机械臂/视觉双 TCP 服务端（共享 SimWorld），不依赖真机；无浏览器/GPU 环境由消费方 skipif 门控。

## 预热与预算口径（强制，#1014 教训）

- **rig 恒预热**：`start_linked_rig` 内 `await asyncio.to_thread(capture.prepare)`（ADR 0025 决策 3，与生产 runner 同口径）。WebGL 冷启动（浏览器拉起 + 出图页就绪 + 首帧全量纹理下发）本机实测 ~7s，远超 VmClient 5s 事务超时——不预热则首个 CAPTURE 必超时、冷却断路器打开、链路中止。
- **预算分层**：冷启动成本只归 prepare（首帧全量纹理下发受 #989 10s 红线约束）；CAPTURE 稳态毫秒级，VmClient 5s 超时只在预热后成立。新 rig/新渲染路径必须走同一预热纪律。
- **不进 CI（用户裁决 2026-08-31）**：本目录用例依赖 playwright + 系统 Edge + 独显，CI 永远 skip；本地全量是唯一验收口径（登记与验收要求见 tests/AGENTS.md「skipif 登记」）。

## 文件词典

- `__init__.py` — 测试包标记。
- `linked_rig_testkit.py` — 联动 e2e 全栈装配单一事实源：仿真双服务端（共享 SimWorld，运动墙钟 time_scale 压缩）+ WebGL 预热（见上「预热与预算口径」）+ 相机模型真值（`camera_ground_truth_testkit` 合成，含 round-trip 自检）发布进 tmp CameraModelStore + 真实客户端/服务对象一体化搭建；`start_linked_rig(..., nine_blocks=)` 支持总决赛九块模式（#1421/#1816，默认六块行为不变）；`start_linked_rig(layout_name=, runtime_root=)` 支持 BJ1 真机布局回放（#1850）：`layout_name` 消费受版本控制布局 fixture（`fixtures/sim_layouts/{bj1,bj1-3}`，装配链 = default_world → LayoutStore.apply → apply_block_heights 等高 30mm，与 runner 同口径）、`runtime_root` 消费主仓库 runtime_config/waypoints.json（复制进 tmp 全量示教，HOME 仍覆盖为 capture_home）；数据入口 `load_layout_fixture`（纯数据 + 块集校验）/`load_runtime_bj1_waypoints`（BJ1 三点位）；任务二观察位定值（`SOURCE_OBS_POSE`/`TARGET_OBS_POSE`/`TASK_CARD_OBS_POSE`/`down_pose`/`OBSERVE_Z`）同在本 testkit 单点定义（#1836 收敛，task2/finals 两测试文件共用）；**相机模型锚定面 = 托盘盘面上的块顶**（生产「块高 = anchor − 槽底」口径，等高 30mm；旧口径锚定台面散块顶会推出块高 0.0235≠0.03，S+2H 叠放复检平面误差翻倍——工包 G 实测定位并修正）；e2e 目录内测试装配一律复用，不各自复制；任务级编排（AgentContext/MotionManager/fake AI 语音）由各测试文件自行装配。
- `fixtures/sim_layouts/` — BJ1 受版本控制布局 fixture（#1850）：`bj1/`（真机六块存档数值原样直写 v2）与 `bj1-3/`（六块真机存档 + 本票构造的青/粉/棕台面散块）+ 真机任务卡图（card1/card2.jpeg）；数据来源为主仓库 gitignored 本地资产 `data/sim_layouts/`，此处即其受版本控制副本。
- `trace_recorder.py` — e2e 共享记录型 logger（#1853 自 test_finals_assembly 私有 `_RecordingLogger` 提升）：`TraceRecorder.log(module, action, data)` 追加 entries 元组 `(module, action, data)` + `entries_with(action_substring)` 查询；注入需要 logger 的生产服务（AgentContext / 标定会话）做诊断留痕；与 #1852 的 E2ETraceWriter（JSONL 文件）职责不同。e2e 目录内测试消费记录型 logger 一律复用此类。
- `calibration_replay.py` — BJ1 完整标定回放驱动（#1853）：`replay_bj1_calibration(rig, tmp_path, recorder)` 按 issue 定稿执行序把「模块 1 homography（anchor → locate 归中 → 三档 27 点扫点 → 求解发布）+ 操作员移块 + 模块 2 plane（盘面/块顶触摸 → 平面存档发布）」在生产 HomographySweepService/PlaneCalibrationService 上整链回放，产物收敛为 `CalibrationReplayResult`；回放开场 `store.discard()` 对齐生产首次标定语义（合成基线 FLANGE_DOWN 基准与示教姿态 90° 工具轴差下 locate 有模型归中轴向错位，无模型粗定位对任意安装转角正确）；失败路径 cancel 会话后原样重抛。
- `test_bj1_calibration_replay.py` — BJ1 标定整链回放测试（#1853）：bj1 rig（#1850 fixture + runtime 航点）+ 四挡 FAST（不动 settle）+ vision_backend/image_dir 对齐生产口径；断言 27 点 confirmed、发布指纹覆盖基线、盘面/块高/台面触摸数值带宽（0.060~0.072 / 0.027~0.033 / 0.054~0.066，含弹簧/接触自然误差）、终态指纹 = 平面档案并入后指纹、recorder 27 条扫点 + 移块留痕；实测墙钟 ~30s（timeout 220）。
- `test_task2_parsed_flow.py` — 已解析任务直入任务二抓放 E2E（#1851，6+0/6+1/5+1 三场景）：session 级 fixture 链（loop_scope=session 统一事件循环——session async fixture 的服务端 task/Announcer 队列跨测试存活前提）= 阶段 1 bj1 rig + #1853 标定回放（用毕即关）→ 阶段 2 bj1-3 rig + 标定产物文件移植（copy + backend.reload，双 rig 因 apply_layout 块集一致性校验无法原地切换块集）+ AgentContext + 部署参数补齐（#1851 复验裁决：target 区 wide 补充站位 target_sub_1 正对板心 z=0.35、开局建图步、颜色档案生产采样链生成）；E2E 直驱 `execute_one`（不经 start()，无 report JSON，以 StepOutcome 序列 + summarize_steps + SimWorld 真值验收，四件套落 `scene_*/outcome_summary.json`）。**当前 3 场景红（如实留档）**：seq=1/4/5 completed 与 row1 槽搜索闭环已实证；剩余 ①row0 目标槽同色歧义恢复在部分可见首站早停 3 共线槽不可重建（src 层组合缺陷）②#1854 source 侧橙源块裁切触发 ③紫块抓取深查 halt——三问题独立，详见 #1851 交付报告。
- `test_assembly_smoke.py` — 全栈冒烟主链路：探活复用业务连接（单客户端语义不假离线）、视觉检测链路（CAPTURE → 渲染当前世界 → OpenCV 检测 + 相机模型解算）对引擎方块真值断言绝对坐标、机器人 GETPOSE/MOVEJ 命令链路。
- `test_task1_linked_flow.py` — 任务一主链路 L2：FakeSpeechClient.emit_wakeup/emit_asr 驱动真实语音事件链，「唤醒 → 意图 → 场景识别 → 播报 → 完成回 IDLE」；断言事件迁移、CAPTURE 落盘新渲染图、证据三件套（taskcard/ai_raw_scene/report）、播报行为与 HOME 运动真值。
- `test_task2_linked_flow.py` — 任务二主链路 L2：建档/逐条抓放全真实对象（板位姿跟随/视觉搜索/归中双拍零 mock）；断言引擎真值（BlockState.IN_SLOT + 托盘槽位色配 + workspace）、播报逐字锁、证据四件套；含注册表全任务同轮 done 的 ALL_DONE 收口。
- `test_finals_assembly.py` — 总决赛九块模式核心场景（#1816 工包G + #1819）：4+0 动态总步数全成功（四步入槽 + 整卡 report/引擎/播报/四字段 JSON 断言）；单叠放 1+1（蓝入黄槽 + 青叠蓝，target_kind=block）全成功（叠放步报告契约 + 引擎承载真值 + 失败自检探针）。#1819 根因登记：stack 序列定向 place 后未回目标区观察位就复检（收尾姿态相机近距贴块、块出 FOV），修复后生产默认门余量充足。
- `test_sim_color_standard.py` — 仿真九色渲染标准锁色（用户 2026-09-18 实测色卡，替换 #1330 工程近似值）：bj1-3 rig 真出图源区帧（探位光心 (−0.20,+0.10)/z0.45，九块全入帧且托盘出帧）+ 生产检测面 `detect_multi_sync` 默认阈值路径，逐色断言恰 1 检出、中心对齐生产投影、采样 HSV 落本色域且不落其余八色域（互斥串色矩阵）、定稿判别段（粉紫/橙棕 V 界、绿/紫 V 下限放宽段）中段非贴边；判别段期望表与 detector.py 头注同源，改色值/光照/阈值须两处同步。webgl_gpu 组（~21s）。
- `test_bj1_layout_rig.py` — BJ1/BJ1-3 真机布局与 runtime 航点回放（#1850）：A 层无渲染快测（fixture 块集校验/三点位解析/装配链等高/九块几何守门——互距、板卡不压、新三块顶面四角经 VirtualCamera 生产投影完整落帧、台面界）；B 层 webgl_gpu 慢测（rig 消费 fixture + runtime 全量示教、九块观察位渲染帧 + yellow/blue/cyan 检出抽验；绿/橙被示教位 FOV 裁切故不抽验，粉/紫 2026-09-18 色卡标准后已 V 互斥可检、本测试保守未扩抽验）。runtime 配置缺失时 B 层整组 skip（本地资产环境在线性守卫，tests/AGENTS.md 登记）。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
