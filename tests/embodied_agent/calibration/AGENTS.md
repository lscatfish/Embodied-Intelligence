# tests/embodied_agent/calibration/ — 标定域测试

标定域纯测试：补偿（数学/经验/会话/归中/报告/存档）、放置校正（数学/迁移/会话/存储标记）、
垂直度、homography sweep 会话/取消/可达性、plane 会话、tool 会话（杯尖偏心双触）、序列引擎、杯偏心。
L0 纯数学与 L1 会话服务对象分层明确；跨域集成（gui 标定路由/前端契约、agent 编排）归 `gui/`、`agent/`。

## 文件词典

- `calibration_session_testkit.py` — 标定会话共享 I/O 替身（issue #682 收敛）：`FakeRobot`/`FakeWaypoints`/`FakePlacementMotion`/`FakeMotionManager`/`FakeVision`/`FakeContext`；homography sweep 与 plane 会话共用，sweep 观察位由测试侧显式注入
- `compensation_testkit.py` — 补偿会话共享装配（issue #783）：会话服务装配与闭环接线单一事实源；`test_compensation_session` 与 `test_compensation_centering` 共用，跨目录复用 camera_model_testkit 与 step_testkit
- `conftest.py` — `config` fixture：VISION_BACKEND=opencv 的 AppConfig（补偿会话测试共用）
- `test_calibration_sequence.py` — 标定动作序列引擎（issue #672）：推进/多点步逐次确认/跳过/不可跳过拒绝/游标守卫/聚合视图/删步骤零改动（引擎无替身直接构造）
- `test_calibration_storage.py` — 放置校正会话标记持久化：未完成 marker 重启存活、显式 clear 才清除
- `test_compensation.py` — 放置自动补偿校正数学层（issue #265）：偏差口径、工具推压估计器与自适应门、共享 yaw 估计器、世界系施加（L0）
- `test_compensation_centering.py` — 补偿会话归中双拍接入（issue #673 期 5）：学习会话三处测量走 CenteredMeasurement、残差口径取精拍帧
- `test_compensation_experience.py` — 补偿经验状态管家（issue #308/#331）：prepare→persist→publish 铁律、持久化失败旧快照继续生效、单层共享 yaw 入账、并发
- `test_compensation_report.py` — 补偿会话报告渲染：report.txt 文本与抓取角回归诊断（纯函数级，直接构造样本不建服务）
- `test_compensation_session.py` — 补偿学习/复验会话行为（issue #265）：学习与复验会话、失败处理、持久化失败保旧账、板跟随提供方与审计日志、会话守卫、通道开关
- `test_compensation_store.py` — 补偿存储层：schema v8 经验/板锚点/会话样本/恢复标记的原子持久化，旧版本加载即报错（兼容已删）
- `test_cup_eccentricity.py` — 杯尖双触解算（issue #658）纯数学：已知偏心合成两触位姿精确恢复、四类守卫（yaw 间隔/姿态一致/z 一致/幅值上限）逐一拒收（L0）
- `test_homography_cancel.py` — Homography 标定会话安全取消（issue #276）：cancel 等在途拍照原子操作完成后再清会话，不打断机械臂命令
- `test_homography_sweep.py` — HomographySweepService 序列会话直测（issue #590/#672）：anchor → tip 杯尖双触 → locate → sweep → review 全游标守卫、质量门、发布链
- `test_placement_correction.py` — 放置校正公开数学与存储接缝：法兰系校正往返、Markley 平均符号不变性、每样本原子 schema 文件与均值派生、证据绑定删除
- `test_placement_migration.py` — ΔT_mean 折算迁移（issue #331/ADR 0013）：swing/twist 分解、跨 RZ 平行度性质、新旧链端到端位姿等价、指纹链失效/重绑编排；journal 崩溃恢复三断点补完与不二次叠加（#1047）；迁移后新采调试样本不再折算的代际一次性（#1046，含跨代际不误拦边界）
- `test_placement_session.py` — PlacementCorrectionService 状态机 agent 级直测（issue #283）：jog 硬边界、confirm 指纹漂移防护、持物/未持物两条取消分叉、断线宽限
- `test_plane_session.py` — PlaneCalibrationService 平面标定序列会话（issue #649）：slot 盘面/table 台面多点步（touch/capture/grid_sweep）、缺省 confirm 中位口径、存档指纹与警告不阻断
- `test_sweep_reachability.py` — homography 可达性纯函数（issue #632）：AUBO-i5 工作半径、档位步长、不可达点定位与报错文案；红线场景为 2026-08-21 现场 IK_FAIL 事故的逐位复刻
- `test_tool_session.py` — ToolCalibrationService 杯尖偏心双触会话直测（issue #735，从 homography 序列拆出）：start（旁路记录 anchor）→ prepare/confirm(tip 双触)/skip(tip) → 落盘发布 + 失效链回调 → end 收口的游标/z 窗口/解算守卫（拒收清空重触）、会话内 jog（仅 tip 放行、仅平移）、已落盘删除；触摸位姿由已知偏心真值按生产同口径合成，解算数学守卫边界锁在 test_cup_eccentricity
- `test_verticality.py` — 吸盘垂直度标定（issue #268/#254）：倾斜数学、存储、会话服务、失效链、序列形态
- `testkit_verticality.py` — 垂直度会话共享替身（issue #647）：名义下视姿态常量与 `FakeRobot`/`FakeWaypoints`/`FakeMotion`/`FakeMotionManager`；gui 侧 `test_verticality_routes.py` 经 sys.path.insert 复用

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
