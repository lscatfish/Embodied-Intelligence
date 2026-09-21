# tests/embodied_agent/calibration/ — 标定域测试

标定域纯测试：补偿（数学/经验/会话/归中/报告/存档）、
垂直度、homography sweep 会话/取消/可达性、plane 测量输入发布（#1878）、tool 会话（杯尖偏心双触）、序列引擎、杯偏心。
L0 纯数学与 L1 会话服务对象分层明确；跨域集成（gui 标定路由/前端契约、agent 编排）归 `gui/`、`agent/`。
手动六自由度放置校正测试（数学/迁移/会话/存储标记）已随机制整套退役删除（issue #594）。

## 文件词典

- `calibration_session_testkit.py` — 标定会话共享 I/O 替身（issue #682/#1821 收敛）：`FakeRobot`（grip/release 计数桩）/`CarriedBlockRobot`（携带块物理世界替身，issue #1863 斜角自检抓放舞步：grip 记块心工具系偏移、release 块随法兰刚体旋转——物理事实 oracle 非生产数学复刻；检测侧经共享可变状态 block_xy/block_angle_deg 读块新位）/`FakeWaypoints`/`FakePlacementMotion`/`FakeMotionManager`/`FakeVision`/`FakeContext` + sweep 会话装配单点归位（`FakeDetection`（读携带块世界态）/`_config`（settle 归零）/`_image_file`/`_make_service`/`_run_locate`/`_run_to_review`（驱动过 selfcheck））；homography sweep 族测试共用（plane 随 #1878 测量输入制无会话不再消费），sweep 观察位由测试侧显式注入，sweep 族测试（sweep/intrinsics/cancel/selfcheck_session）共享装配
- `compensation_testkit.py` — 补偿会话共享装配（issue #783）：会话服务装配与闭环接线单一事实源；`test_compensation_session` 与 `test_compensation_centering` 共用，跨目录复用 camera_model_testkit 与 step_testkit
- `conftest.py` — `config` fixture：VISION_BACKEND=opencv 的 AppConfig（补偿会话测试共用）
- `test_calibration_sequence.py` — 标定动作序列引擎（issue #672）：推进/多点步逐次确认/跳过/不可跳过拒绝/游标守卫/聚合视图/删步骤零改动（引擎无替身直接构造）
- `test_compensation.py` — 放置自动补偿校正数学层（issue #265）：偏差口径、工具推压估计器与自适应门、共享 yaw 估计器、世界系施加（L0）
- `test_compensation_centering.py` — 补偿会话归中双拍接入（issue #673 期 5）：学习会话三处测量走 CenteredMeasurement、残差口径取精拍帧
- `test_compensation_experience.py` — 补偿经验状态管家（issue #308/#331）：prepare→persist→publish 铁律、持久化失败旧快照继续生效、单层共享 yaw 入账、并发
- `test_compensation_report.py` — 补偿会话报告渲染：report.txt 文本与抓取角回归诊断（纯函数级，直接构造样本不建服务）
- `test_compensation_session.py` — 补偿学习/复验会话行为（issue #265）：学习与复验会话、失败处理、持久化失败保旧账、板跟随提供方与审计日志、会话守卫、通道开关
- `test_compensation_store.py` — 补偿存储层：schema v8 经验/板锚点/会话样本/恢复标记的原子持久化，旧版本加载即报错（兼容已删）
- `test_cup_eccentricity.py` — 杯尖双触解算（issue #658）纯数学：已知偏心合成两触位姿精确恢复、四类守卫（yaw 间隔/姿态一致/z 一致/幅值上限）逐一拒收（L0）
- `test_homography_cancel.py` — Homography 标定会话安全取消（issue #276）：cancel 等在途拍照原子操作完成后再清会话，不打断机械臂命令
- `test_homography_selfcheck.py` — 斜角自检纯数学 L0（issue #1863）：2026-09-18 真实六步回归（五步 |α|≥12° 反解 e 全落锚定记录邻域、均值 e 前向预测全部六步 ≤0.2mm、α≈0 步杠杆不足拒解）、杠杆口径与 360° 表示归一
- `test_homography_selfcheck_session.py` — SelfCheckStep 会话集成 L1（issue #1863）：e=(−3.06,+0.69)mm 场景解出并自动校正（复检 r≈0、发布落 world_offset）、e=0 直接过、交替滑移阻断发布不落库、预旋后杠杆不足报错、重扫转移偏移、必需步拒跳；携带块物理世界替身 CarriedBlockRobot（grip 记工具系偏移、release 块随法兰刚体旋转——物理事实 oracle）
- `test_homography_sweep.py` — HomographySweepService 序列会话直测（issue #590/#672/#1863）：anchor → locate → sweep → selfcheck → review 全游标守卫、质量门、发布链；会话装配/检测替身收敛 calibration_session_testkit（#1821）
- `test_homography_intrinsics.py` — 候选求解（自 selfcheck 步，issue #1863 前移）有效焦距估计编排（issue #1811）：错先验恢复并发布估计焦距（模型 focal=估计值）、先验换内存不影响已发布模型、每档 6 点 unobservable 拒发布留旧模型、零畸变 gated 候选估计照常；装配/检测替身收敛 calibration_session_testkit（#1821），不依赖兄弟测试模块
- `test_plane_publish.py` — PlaneCalibrationService 测量输入制（#1878）：publish(block_height_mm, slot_height_mm) 一步发布（盘面 = anchor − 块高、台面 = 盘面 − 槽高）、前置校验/警告不阻断/重复发布覆盖/触摸会话面退役契约
- `test_sweep_reachability.py` — homography 可达性纯函数（issue #632）：AUBO-i5 工作半径、档位步长、不可达点定位与报错文案；红线场景为 2026-08-21 现场 IK_FAIL 事故的逐位复刻
- `test_tool_session.py` — ToolCalibrationService 杯尖偏心双触会话直测（issue #735，从 homography 序列拆出）：start（旁路记录 anchor）→ prepare/confirm(tip 双触)/skip(tip) → 落盘发布 + 失效链回调 → end 收口的游标/z 窗口/解算守卫（拒收清空重触）、会话内 jog（仅 tip 放行、仅平移）、已落盘删除；触摸位姿由已知偏心真值按生产同口径合成，解算数学守卫边界锁在 test_cup_eccentricity
- `test_verticality.py` — 吸盘垂直度标定（issue #268/#254）：倾斜数学、存储、会话服务、失效链、序列形态
- `testkit_verticality.py` — 垂直度会话共享替身（issue #647）：名义下视姿态常量与 `FakeRobot`/`FakeWaypoints`/`FakeMotion`/`FakeMotionManager`；gui 侧 `test_verticality_routes.py` 经 sys.path.insert 复用

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
