# tests/simulator/ — 仿真测试骨架（世界模型/TCP 服务端/Web 面板/渲染/布局存档）

tests/ 单树三块中的 simulator 块（原 tests_simulator/ 并入，issue #528）：pyproject testpaths 已含本目录，`uv run pytest tests/` 即全量，单块快跑 `uv run pytest tests/simulator/`。测试只依赖 src/simulator/（仿真世界/渲染器/机械臂 TCP 服务/视觉 TCP 服务）与 src/ 侧真实硬件客户端与服务对象（RobotClient / VmClient / RobotService / VisionService），不在测试里复刻生产算法。

## 文件词典

- `camera_ground_truth_testkit.py` — 相机模型合成真值 testkit（#697 期 1，单一实现）：仿真世界 ground truth 经 `VirtualCamera.project` 产出像素↔基坐标 mm 点对喂生产 `GlobalCameraModel.calibrate`（含畸变自标定，合成方向与生产 transform 相反）；内置 round-trip 自检显式穿越字段语义全分支（单位/参考位姿/锚定面高度错配必炸红）；test_e2e_assembly 与 render/webgl/test_vision_webgl 两处共用（tools/task2_verify/linked_rig_testkit 消费方已随 rig 退役，2026-10-01）。
- `render_testkit.py` — 渲染测试共享替身：`make_capture_service()`（生产 CaptureService + 快照数学，renderer 缺省 FakeJpegRenderer）、`make_render_state()`（默认 RenderState：内置光照 + 生产材质目录 + 零畸变）、`FakeJpegRenderer`（只伪造浏览器 I/O，记录 prepare/render 收到的 RenderSnapshot）、`webgl_available()`（WebGL 测试 skipif 守卫）、`start_panel_server[_thread]()`（面板服务托管出图页，WebGLRenderer.page_url 指向它）、任务卡纹理方向 fixture（asymmetric_card_png / card_quadrant_pixels / assert_card_quadrant_orientation，#960 GPU 语义）。面板/视觉 TCP/runner 等协议与状态链路测试经它注入完整出图链。
- `sim_testkit_data.py` — simulator 测试数据单一事实来源（#576 手法，issue #607）：仿真视觉服务航点透传标签 `SOURCE_AREA_OBS` / `TARGET_AREA_OBS`（building 侧生产航点常量的仿真镜像，受依赖方向约束不做 import，改名人工对齐）；测试引用航点名一律经此模块符号，不手打字面量；`sim_` 前缀避免与 agent 侧 testkit_data.py 在扁平 sys.path 全量收集时同名遮蔽。
- `sim_world_testkit.py` — simulator 世界操作测试共享助手（issue #1143，单一实现）：抓取几何常量与流程助手（`GRIP_Z` / `HOVER_Z` / `_down_pose` / `_descend_to` / `_grip_block` / `_tip_block_side`），曾在 world_model / world_ops / panel_ux / yaw_animator / robot_server / layout_store / motion_executor / e2e_assembly / render/webgl/test_vision_webgl 九处逐字复制；测试引用一律经此模块符号，改抓取/放倒口径只动本文件。
- `test_e2e_assembly.py` — 端到端装配联调（issue #409，本骨架核心验收）：不改一行 src，真实 RobotService + VisionService(OpenCV 后端) + 全局相机模型对仿真双 TCP 服务端（共享 SimWorld）跑通 6 方块按色入对槽闭环，测试侧只编排 find_tray → find_block → pick_at → place_at → measure_placement（落槽测量复测，confirm_placed bool 包装已随 #1333 W3b-B2 退役）；`assembly_rig` fixture + 任务卡拍照非空用例。保真口径（#1144/#1146/#1147/#1014）：mount 经 `load_toolhead_mount()` 从 simulator.yaml 真相源加载（拍照位法兰 X 预偏 −dx、Y 预偏 +dy 对准光心）；任务卡写入走唯一写口 `set_card_image`；rig 起服务后 `asyncio.to_thread(capture.prepare)` 预热（ADR 0025 决策 3，冷启 ~7s > VmClient 5s 超时）；腕部光显式锁灯开漏检期间关闭（#1171 二分实证：灯开源区方块 OpenCV 漏检、灯关全绿，修复后撤掉）。
- `test_layout_store.py` — LayoutStore 序列化层（issue #507）：tmp_path 下 save → 全新世界 apply 逐字段一致（工作台/托盘/卡片位姿、翻倒四元数、图片字节无损 round-trip、last 指针）、同名覆盖、持有中拒绝、损坏存档报错带路径、删除清指针；SimWorld.apply_layout 持有拒绝一并覆盖。
- `test_motion_executor.py` — MotionExecutor 直测（issue #481，不经 TCP）：time_scale 加速时长、STOP 打断、碰撞钳制回退、工作半径拒绝、挡位/构造参数校验；TCP 协议行为由 test_robot_server.py 兜底。
- `test_mount_config.py` — simulator.yaml 安装参数加载（ADR 0018 / #444 票 06）：文件缺失→内置默认、部分字段回落、未知键/非法 YAML 报错不兜底；collision、camera 畸变、lighting 完整定义（预设表/腕部光/阴影/PT）、materials、render 后端/引擎/OptiX 档位各节的加载与写回（ruamel round-trip 保留注释）、OptiX 档位镜像 native registry；面板帧预览分辨率用例（webgl 守卫）。
- `test_panel_app.py` — Web 面板 REST 契约（issue #407）：快照 schema 与 SimWorld.snapshot 一致、裁判操作写世界且快照立即可见、工作台锁定语义、任务卡图片上传/取回、randomize 带种子可复现、reset 就地重置；不测 JS。
- `test_panel_arm.py` — 面板机械臂控制 + 场景锁（issue #457）：点动一步位姿变化（平移 mm/旋转 °）、直达 FAST 挡到位、参数校验 400、未注入执行器 503、场景锁 409 与锁中臂可动、锁是会话态内存；运动经 MotionExecutor（与 TCP 通道共享同一运动语义/串行锁）。
- `test_panel_distortion.py` — 面板镜头畸变端点（#795/#923）：GET/POST /api/camera/distortion + save/reload 读写共享 RenderState 唯一运行态、保存写回 simulator.yaml camera 节、非法 body 422；真实 WebGL 畸变 warp 语义由 render/webgl/ 锁定。
- `test_panel_layouts.py` — 面板布局存档端点（issue #507）：tmp_path 注入 LayoutStore 绝不碰仓库 data/；GET 列表、save/load 端到端、持有中 ok:false、未知名 404、场景锁 409、运动中 409（真实在途运动驱动）。
- `test_panel_lighting.py` — 面板环境光档端点（#795/#923）：GET/POST /api/render/lighting 读写共享 RenderState、只动环境光层（腕部光以世界真值 toolhead.light_on 为准，DO_00 协议唯一写源）、未知预设 id 前移校验 422；真实 WebGL 亮度语义由 render/webgl/ 锁定。
- `test_panel_materials.py` — 面板表面材质端点（#742/#752 PR-3/#923）：GET /api/materials（available 按档案 surface 归组，MaterialCatalog 唯一扫描源）与 POST activate（写共享 RenderState，档案不存在/归属错配 422）、档案目录缺失抛 SimulatorError。
- `test_panel_mount.py` — 面板工具头调参端点（issue #469）：GET/POST /api/toolhead/mount（吸盘 rematerialize 重建引擎场景）、保存写回 simulator.yaml、重置、运动中 409、非法吸盘倾角 422；文件路径经 monkeypatch 引到 tmp_path。
- `test_panel_optix_profile.py` — 面板 OptiX 档位端点与切换服务（#961/ADR 0025 决策 8）：路由层 422/409；服务层替身 I/O 直测 apply 候选先就绪再换入、并发切档拒绝、事件循环不被阻塞；CaptureService.replace_renderer 竞态不泄漏候选、close 后不复活。
- `test_panel_ux.py` — 面板 #503 端点：grip/release 直调 SimWorld.grip()/release()（与 TCP GRIP/RELEASE 同一底层）、扶正/yaw 步进受场景锁约束、拖拽落点钳制在围栏内（工作台自身不钳制）。
- `test_physics_world.py` — physics 引擎封装单元测试（#444 票 02）：自由落体静止于台面、摩擦滑动、同条件确定性、add_box/add_plane/get_pose/set_pose/weld/unweld/contacts 各方法契约与 weld 相对位姿锁定。
- `test_renderer.py` — 渲染层纯 Python 测试：camera.py 投影数学 L0（#752 保留，CI 可跑）、capture_filename 真机命名回归、RenderState 状态切换与快照隔离、CaptureService 生命周期（#923/ADR 0025 快照架构 L0/L1）；渲染内容语义在 render/webgl/ 锁定。
- `test_robot_server.py` — 仿真机械臂 TCP 服务端（issue #405）：真实 RobotClient 直连 127.0.0.1 临时端口跑通连接/运动命令/抓放全流程/错误路径/STOP（裸 socket 发原始命令行）；碰撞钳制（#444 票 06）下探豁免/侧向截停/超限仅内部日志。
- `test_sim_cli.py` — 三件套一键启动（issue #408）：runner 集成测试用真实 RobotClient + VmClient 探活、CAPTURE 落盘（注入 FakeJpegRenderer）、任务取消后三端口全释放；布局恢复/损坏回退/DO_00 灯光命令/单 CardTextureService/材质接线各 wiring 用例；CLI 解析（CliRunner，`embodied-sim` 入口默认值取自 SimSettings）。
- `test_vision_server.py` — 仿真视觉 TCP 服务端协议层回归（issue #406）：真实 VmClient 直连 PING/CAPTURE 出图落盘（真机 00_*.jpeg 命名）/滚动保留/非法命令与故障注入；依赖真实渲染内容的用例已迁 render/webgl/test_vision_webgl.py。
- `test_world_coords.py` — simulator/world/coords.py 纯坐标变换 L0（issue #869）：正/逆变换回代、直立四元数、xy_within_square 边界；闭式解 + robot_protocol 公共实现作 oracle，不复刻生产公式（同一数学不重复经 SimWorld 方法层锁）。
- `test_world_model.py` — SimWorld 世界模型：坐标换算、弹簧引擎化语义（压缩边界/倾斜移心/安装下垂）、抓放全流程（容纳域/倾斜吸嘴/泵自动吸附/释放落点）、随机布局、快照、工作半径、rematerialize/reset、任务卡字节不进序列化视图。
- `test_suction_carry_eccentricity.py` — 携带旋转致偏心物理回归（#1937）：倾斜吸盘锥摆经焊接锁定拖偏携带块——tilt=0 零偏心对照 + 偏心随倾角单调 + 效应标定锚（2.4°@Δ41°≈1.2mm，对齐实机黄块事件）；改弹簧/焊接/吸附建模时红 = 行为破坏。
- `test_world_ops.py` — 世界高阶操作（#503/#549）：隐形围栏物理、翻转方块扶正（XY 不变、持有中拒绝）、对象 yaw 步进（托盘整板旋转/移动时骑板钢体随动，含翻倒保持）、拖拽钳制纯函数。
- `test_yaw_animator.py` — YawAnimator 直测（#553/spec #561，不经 HTTP）：分步推进终态与原子 rotate_yaw 等价、恒角速度节奏、打断续转、动画中世界可读且逐采样满足骑板随动不变量、stop_and_wait 让位、前置校验零触碰世界；面板端点行为由 test_panel_ux 兜底。

## 子目录

- `panel_js/` — Web 面板/scene 前端纯逻辑 node 单测（.mjs），见 [panel_js/AGENTS.md](panel_js/AGENTS.md)
- `render/` — 渲染层共享测试（后端选择/RenderState/共享契约）与 webgl、optix 两 adapter 子目录，见 [render/AGENTS.md](render/AGENTS.md)

## 基建约定

- **种子约定**：world 与 renderer 各用独立 `random.Random(seed)`，互不污染；固定 `_SEED = 42` 使布局、渲染噪声、释放落点微扰全部可复现。`time_scale=100` 压缩运动墙钟，`step_hz=2` 压低插值步数（Windows 上 asyncio.wait_for 每步 ~5ms 定时器开销），叠加保证单测 <5s；AppConfig 显式置 `grip_settle_s`/`release_settle_s = 0`（仿真无真空/残压物理，settle 只是真机盲等时序）、`z_lower_m = 0`（仿真工作台在 z=0）、挡位 FAST。
- **起三件套**：`assembly_rig`（test_e2e_assembly）只起装配闭环需要的两个 TCP 服务端（机械臂 + 视觉），共享同一 SimWorld：port=0 系统分配临时端口，启动后经 server.port 读真值再构造真实客户端对接；Web 面板不参与装配闭环，覆盖见 test_panel_app / test_sim_cli（run_sim 起完整三件套，一键启动集成验证在 test_sim_cli::test_run_sim_full_stack_and_graceful_shutdown）。
- **标定层 ground truth**：由仿真世界 ground truth 生成（camera_ground_truth_testkit 单一实现，#697 路子，非复刻生产数学）：方块顶面平面 3×3 网格世界点经 VirtualCamera 投影得像素，与基坐标 mm 真值配对喂真实 GlobalCameraModel.calibrate；装配闭环全程驱动真实 RobotService + VisionService(OpenCV 后端) + HomographyCatalog。
- **图片 fixture**：全部由渲染器/cv2 现场生成，不依赖 data/（已 gitignore）；测试替身只伪造 I/O（连接、拍照、运动下发），检测/位姿合成/homography 数学一律走生产实现。
- **GPU 串行化**：本目录真出图测试（test_e2e_assembly、test_mount_config 面板帧预览）与 render/webgl、render/optix 的 GPU 测试统一 `xdist_group("render_gpu")` 单 worker 串行，详见 tests/AGENTS.md。

---
写/改测试前先读 [`tests/AGENTS.md`](../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
