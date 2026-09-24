# tests/embodied_agent/e2e/ — 端到端联动测试：真实服务对象 ↔ 仿真双服务端全栈（L2）

L2 集成层：真实 RobotClient/RobotService/VisionService/WaypointManager 接仿真机械臂/视觉双 TCP 服务端（共享 SimWorld），不依赖真机；无浏览器/GPU 环境由消费方 skipif 门控。

**单文件裁决（用户 2026-09-25）**：本目录只保留一个测试文件 `test_task2_sim_chain.py`（历届 e2e 场景合并体）；辅助件为该测试的支撑模块，不新增兄弟测试文件——新场景一律并入该文件。

## 预热与预算口径（强制，#1014 教训）

- **rig 恒预热**：`start_linked_rig` 内 `await asyncio.to_thread(capture.prepare)`（ADR 0025 决策 3，与生产 runner 同口径）。WebGL 冷启动（浏览器拉起 + 出图页就绪 + 首帧全量纹理下发）本机实测 ~7s，远超 VmClient 5s 事务超时——不预热则首个 CAPTURE 必超时、冷却断路器打开、链路中止。
- **预算分层**：冷启动成本只归 prepare（首帧全量纹理下发受 #989 10s 红线约束）；CAPTURE 稳态毫秒级，VmClient 5s 超时只在预热后成立。新 rig/新渲染路径必须走同一预热纪律。
- **不进 CI（用户裁决 2026-08-31）**：本目录用例依赖 playwright + 系统 Edge + 独显，CI 永远 skip；本地全量是唯一验收口径（登记与验收要求见 tests/AGENTS.md「skipif 登记」）。

## 文件词典

- `__init__.py` — 测试包标记。
- `linked_rig_testkit.py` — 联动 e2e 全栈装配单一事实源：仿真双服务端（共享 SimWorld，运动墙钟 time_scale 压缩）+ WebGL 预热（见上「预热与预算口径」）+ 相机模型真值（`camera_ground_truth_testkit` 合成，含 round-trip 自检）发布进 tmp CameraModelStore + 真实客户端/服务对象一体化搭建；`start_linked_rig(..., nine_blocks=)` 支持总决赛九块模式（#1421/#1816，默认六块行为不变）；装配含生产同构热更新订阅（`store.add_subscriber` → `vision.reload/remove_camera_model`，cli 组合根同款——漏接则标定回放发布后 backend 持旧基准、姿态守卫拒解，#1884）；`start_linked_rig(layout_name=, runtime_root=)` 支持 BJ1 真机布局回放（#1850）：`layout_name` 消费受版本控制布局 fixture（`fixtures/sim_layouts/{bj1,bj1-3}`，装配链 = default_world → LayoutStore.apply → apply_block_heights 等高 30mm，与 runner 同口径）、`runtime_root` 消费主仓库 runtime_config/waypoints.json（复制进 tmp 全量示教，HOME 仍覆盖为 capture_home；runtime 路径下 fixture 布局先经 `reanchor_layout_to_waypoints` 重锚——fixture 冻结示教当时几何、真机挪桌重教 obs 后脱同步（2026-09-19 实测 obs 首帧拍空桌），台面块簇平移到 source obs 相机落点下、托盘组（盘+板上块+卡）到 target obs 相机落点下，组内相对位形保持档案原样、越界显式报错）；`fov_deg=`（实机 FOV 对齐，#1892 后续）：RenderState.camera_fov_deg 与真值模型合成同参注入（渲染视野与模型焦距一致，实机 camera_model fx≈3458 → 47.9°），缺省 None = sim 默认 60° 行为不变；数据入口 `load_layout_fixture`（纯数据 + 块集校验）/`load_runtime_bj1_waypoints`（BJ1 三点位）/`reanchor_layout_to_waypoints`（obs 重锚纯数据变换；相机落点 = 视轴与台面交点——零倾角下与光心 xy 等价、挂装倾斜时布局自锚到歪相机实际看向处，#1882）；任务二观察位定值（`SOURCE_OBS_POSE`/`TARGET_OBS_POSE`/`TASK_CARD_OBS_POSE`/`down_pose`/`OBSERVE_Z`）同在本 testkit 单点定义（#1836 收敛）；**相机模型锚定面 = 托盘盘面上的块顶**（生产「块高 = anchor − 槽底」口径，等高 30mm）；e2e 目录内测试装配一律复用，不各自复制。
- `fixtures/sim_layouts/` — BJ1 受版本控制布局 fixture（#1850）：`bj1/`（真机六块存档数值原样直写 v2）与 `bj1-3/`（六块真机存档 + 青/粉/棕台面散块）+ 真机任务卡图（card1/card2.jpeg）；数据来源为主仓库 gitignored 本地资产 `data/sim_layouts/`，此处即其受版本控制副本。
- `trace_recorder.py` — e2e 共享记录型 logger（#1853）：`TraceRecorder.log(module, action, data)` 追加 entries 元组 `(module, action, data)` + `entries_with(action_substring)` 查询；注入需要 logger 的生产服务（AgentContext / 标定会话）做诊断留痕；与 `E2ETraceWriter`（JSONL 文件）职责不同。消费记录型 logger 一律复用此类。
- `e2e_trace.py` — #1852 任务二 E2E JSONL 追踪写手：`E2ETraceWriter`（构造锚定 run_id/layout，`emit` 每行恰一 JSON 对象、文件写入全经 `asyncio.to_thread`，close 后 emit 抛 RuntimeError）+ `image_fingerprint`（sha256 前 16 位——二进制图片绝不入 JSONL，只记路径+fingerprint）。顶层固定字段：`schema_version("1")/run_id/wall_time(ISO8601)/mono_ms(time.monotonic 毫秒)/event/source/seq/phase/layout/payload`；事件词表全集见 `EVENTS`；发射须独占 await 顺序调用（不并发，不加锁）。
- `judge_actions.py` — #1852 安全裁判移动：`JudgeAction`（trigger=before_source/target_observation、kind=block/tray、color、x_m/y_m/yaw_rad **工作台局部系**——与 `SimWorld.set_block_pose/set_tray_pose` 同口径）+ `apply_judge_action`（留痕前 truth → 安全校验 → 公开接口写入 → 留痕后 truth；block 拒 GRIPPED/IN_SLOT、tray 拒持有中；拒绝 = trace `judge_move` payload.rejected 后正常返回 False）+ `world_truth`（公开字段紧凑真值）。只在测试侧消费；裁判注入边界 = `run_parsed_tasks(judge={seq: [action, ...]})` 步前执行。
- `calibration_replay.py` — BJ1 完整标定回放驱动（#1853）：`replay_bj1_calibration(rig, tmp_path, recorder)` 按生产执行序把「模块 1 homography（anchor → locate 归中 → 三档 27 点扫点 → 求解发布）+ 操作员移块 + 模块 2 plane（#1878 测量输入制）」在生产 HomographySweepService/PlaneCalibrationService 上整链回放，产物收敛为 `CalibrationReplayResult`；回放开场 `store.discard()` 对齐生产首次标定语义；**几何随活世界推导**（anchor 触摸位 = 当前真实绿块正上方；扫点步长按可达性闸建议手填；移块位从重锚后活世界计算）；扫点后走 #1863 selfcheck 斜角自检强制闸；失败路径 cancel 会话后原样重抛。
- `test_task2_sim_chain.py` — **唯一 e2e 测试**（2026-09-25 合并体：#1892 实机数据链 7 场景 + #1851 直驱驱动件内联 + #1816/#1819 总决赛九块叠放折叠）。基于真机 runtime_config（waypoints / observation_stations / camera_model）结合 Sim，在**真实挂载点位**下跑真实业务管线（execute_one + 消歧/跨帧/板位姿/抓放/复检全生产实现，只调用不修改不加探针）。rig = bj1 fixture + runtime_root 重锚 + **实机 FOV**（camera_model fx 反推，渲染与合成模型同参）+ 真实标定回放模型 + 实机观察站位 + 颜色采样。场景矩阵：S0 基线（检测 vs 世界真值 xy/rz + 放置三自由度）；S1a 托盘旋转-建图前 yaw=45°；S1b 托盘旋转-步间 judge +45°（FRAME_ANGLE_JUMP 跟随）；S2 物块旋转；S3 三槽可见（跨帧拼板恢复）；S4 两槽可见（短基线诚实中止）；S5 同色消歧（hint 择真 + AMBIGUITY 跟随）；S6 小角度角落槽复检（#1905）；F1 总决赛单叠放 1+1（bj1-3 九块 rig + 标定产物移植 + orchestrator 全链：唤醒→意图→start 建档→抓放→报告，蓝入黄槽 + 青叠蓝，播报/报告 dependency_seq 契约 #1844 + 叠放真值）。共享驱动件（`run_parsed_tasks`/`_prior_builder`/`_fail_with_diagnostics`/`default_runtime_config_root`）已内联本文件。断言：块 xy vs 槽心 ≤5mm、块最终 rz vs 槽 rz ≤2°（mod 90）、检测精度、槽心网格 round-trip、无静默误放。

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
