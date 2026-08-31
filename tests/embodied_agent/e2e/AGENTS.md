# tests/embodied_agent/e2e/ — 端到端联动测试：真实服务对象 ↔ 仿真双服务端全栈（L2）

L2 集成层：真实 RobotClient/VmClient/RobotService/VisionService/WaypointManager 接仿真机械臂/视觉双 TCP 服务端（共享 SimWorld），不依赖真机；无浏览器/GPU 环境由消费方 skipif 门控。

## 预热与预算口径（强制，#1014 教训）

- **rig 恒预热**：`start_linked_rig` 内 `await asyncio.to_thread(capture.prepare)`（ADR 0025 决策 3，与生产 runner 同口径）。WebGL 冷启动（浏览器拉起 + 出图页就绪 + 首帧全量纹理下发）本机实测 ~7s，远超 VmClient 5s 事务超时——不预热则首个 CAPTURE 必超时、冷却断路器打开、链路中止。
- **预算分层**：冷启动成本只归 prepare（首帧全量纹理下发受 #989 10s 红线约束）；CAPTURE 稳态毫秒级，VmClient 5s 超时只在预热后成立。新 rig/新渲染路径必须走同一预热纪律。
- **不进 CI（用户裁决 2026-08-31）**：本目录用例依赖 playwright + 系统 Edge + 独显，CI 永远 skip；**本地全量是唯一验收口径**——改渲染/纹理/net/视觉链路的 PR 合并前必须本地跑过 `uv run pytest tests/ -q`（历史教训：#923 后本目录全 ERROR 三周无人察觉）。

## 文件词典

- `__init__.py` — 测试包标记。
- `linked_rig_testkit.py` — 联动 e2e 全栈装配单一事实源：仿真双服务端（共享 SimWorld，运动墙钟 time_scale 压缩）+ WebGL 预热（见上「预热与预算口径」）+ 相机模型真值（`camera_ground_truth_testkit` 合成，含 round-trip 自检）发布进 tmp CameraModelStore + 真实客户端/服务对象一体化搭建；e2e 目录内测试装配一律复用，不各自复制；任务级编排（AgentContext/MotionManager/fake AI 语音）由各测试文件自行装配。
- `test_assembly_smoke.py` — 全栈冒烟主链路：探活复用业务连接（单客户端语义不假离线）、视觉检测链路（CAPTURE → 渲染当前世界 → OpenCV 检测 + 相机模型解算）对引擎方块真值断言绝对坐标、机器人 GETPOSE/MOVEJ 命令链路。
- `test_task1_linked_flow.py` — 任务一主链路 L2：FakeSpeechClient.emit_wakeup/emit_asr 驱动真实语音事件链，「唤醒 → 意图 → 场景识别 → 播报 → 完成回 IDLE」；断言事件迁移、CAPTURE 落盘新渲染图、证据三件套（taskcard/ai_raw_scene/report）、播报行为与 HOME 运动真值。
- `test_task2_linked_flow.py` — 任务二主链路 L2：建档/逐条抓放全真实对象（板位姿跟随/视觉搜索/归中双拍零 mock）；断言引擎真值（BlockState.IN_SLOT + 托盘槽位色配 + workspace）、播报逐字锁、证据四件套；含注册表全任务同轮 done 的 ALL_DONE 收口。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
