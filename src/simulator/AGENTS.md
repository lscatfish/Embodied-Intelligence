# simulator/ — 仿真世界模型、渲染器、仿真 TCP 服务与一键启动

一句话定位：顶层按领域子包组织（issue #527）。`config/` 是配置子包（`mount` 加载 `simulator.yaml` 安装参数，ADR 0018 + `settings` 提供端口/image_dir 默认值，SimSettings 从 .env 实时加载）；`world/` 是纯 Python、无 I/O、无 asyncio 的世界数据模型子包（issue #403：`entities/spring/errors` 值类型 + `world` 聚合根 SimWorld + `layout` 默认布局工厂）；`physics/` 是 mujoco 3D 物理引擎封装服务对象包（issue #444，ADR 0019：程序化建模 + 固定 dt 步进 + weld 约束 + 接触查询，mujoco API 不泄漏到包外）；`render/` 是渲染子包（camera 腕部虚拟相机 + SceneRenderer 抽象/照片命名 + `availability`/`optix`/`selection` 启动期分级后端选择 #925/ADR 0025；实现 = `render/webgl/` 的 WebGLRenderer（经 headless Edge 向出图页要图，issue #752）+ `render/optix/` 的 OptixRenderer（PR-B sidecar wheel adapter，#925 接入））；`motion/` 是运动执行器子包（issue #481，五档时长模型/slerp 插值/碰撞钳制/STOP/串行锁，deep module，供 TCP 与未来面板共用）；`net/` 是仿真 TCP 服务端子包（`robot_server` 全真 AUBO 协议薄 adapter，issue #405 + #481 转调执行器，真运动时长 + 真物理；`vision_server` VmClient 兼容、CAPTURE 出真渲染图，issue #406）；`store/` 是布局存档存取服务对象子包（`layout_store`，issue #507，唯一文件 I/O 层：世界快照 ↔ `data/sim_layouts/<名>/` 下的 layout.yaml + 卡片图片，世界层保持无 I/O）；`web/` 是仿真 Web 面板（issue #407）；顶层 `runner` 把共享同一 SimWorld 的三件套一键拉起（issue #408，显式构造 MotionExecutor 注入 robot_server），`cli` 是独立启动入口 `embodied-sim`（issue #449，不再寄生 Agent CLI），`__init__.py` 是纯 docstring 包声明（issue #530 已消除门面，符号一律走定义模块全路径）。以上是全量仿真长线分支（sim）的全部件。

## 文件地图
- `README.md` — 使用说明（快速启动 / CLI 参数 / 面板操作 / 测试 / 保真度特性 / 与冒烟服务区别）
- `__init__.py` — 纯 docstring 包声明（issue #530 门面 re-export 已全部消除；符号经定义模块全路径导入）
- `cli.py` — 独立启动入口 `embodied-sim`（issue #449）：`simulator.cli:main` 注册于 pyproject `[project.scripts]`；参数见下方「一键启动」；日志初始化（stdlib）在本入口完成，不依赖 `embodied_agent.logging_utils`
- `runner.py` — 三件套一键启动编排（issue #408）：`run_sim(...)` 构造同一个 SimWorld（`default_world(seed)`，渲染器噪声同种子确定性）共享注入 robot_server + vision_server + panel_app，同一事件循环拉起；**同一个 MotionExecutor 显式构造后同时注入 robot_server 与 panel_app**（`create_panel_app(world, panel_renderer, executor=executor, layout_store=layout_store)`，#457 面板机械臂按钮与 TCP 通道共用同一运动语义/串行锁/STOP）；**渲染装配（#923/#925/ADR 0025）**：单一 `RenderState`（lighting/materials/render 节加载为唯一运行态）+ CAPTURE（全分辨率）/面板预览（768×512 raster）两个 `CaptureService`（快照原子组装→adapter 出图）共享同一状态与世界；CAPTURE adapter 缺省经 `select_capture_renderer`（render/selection.py，#925）启动期选择（backend=webgl 严格用 `render.webgl.engine`、optix 显式启用（`render.optix.profile` 选档）、auto 分级降级——缺省仍 webgl）；**启动顺序（#925 重排）**：面板静态服务先起（出图页由面板托管，探测临时页面也依赖它）→ 面板预览 prepare → CAPTURE 选择（probe→构造→prepare，返回已就绪 adapter，失败原样抛出不降级）→ vision server 才创建（CAPTURE 出图服务是其构造依赖）→ robot/vision TCP → 物理 ticker → `on_started`（对外就绪前渲染必然已就绪，ADR 0025）；**DO_00 腕部光（#795/#923）**：LIGHT_ON/OFF 唯一写 `world.toolhead.light_on`，渲染快照每帧读真值（渲染器零状态、无联动回调）；环境档启动初值 = `lighting.active`，面板/API 切换只写 RenderState 运行态；反向不打通：切环境档不回写 light_on；**面板预览专用低分辨率渲染器（issue #642）**：`PANEL_PREVIEW_WIDTH/HEIGHT`=768×512（3:2 与相机同构图/同 HFOV/同畸变，像素量 1/16 ≈ 27ms/帧）注入 panel_app——frame.jpeg 全分辨率渲染一帧 ~430ms 会拖死面板事件循环；CAPTURE 仍走全分辨率权威渲染器；**出图引擎接线（拟真渲染）**：CAPTURE 渲染器引擎/路径追踪采样数 = simulator.yaml `render` 节（`load_render_config`，缺省 pathtrace + 16 采样）注入；面板预览渲染器恒 `engine="raster"`——frame.jpeg 是交互轮询路径，不吃路径追踪的单帧采样累积与着色器编译耗时；**启动恢复 last 布局（issue #507）**：`layout_root` 参数（缺省 `data/sim_layouts/`，测试注入 tmp 目录）——世界构造后、服务拉起前经 `LayoutStore.read_last` 读指针，有效则 `store.apply(world, last)`（成功才刷新指针），指针缺失/失效/存档损坏 → `_log.warning` + 回默认布局（#507 定案语义，非兜底）；等面板进入服务态后回调 `on_started(SimEndpoints)`（port=0 时透出系统分配真值，供测试/调用方对接）；**渲染 adapter 注入缝（签名只增不改）**：`capture_renderer`/`panel_renderer` 可选参数缺省构造 WebGLRenderer（生产路径，包进 CaptureService），测试注入替身（FakeJpegRenderer，经 testkit make_capture_service 包装）后布局恢复等纯逻辑测试无浏览器环境也能跑；面板启动失败原样抛出不兜底；Ctrl+C（uvicorn 信号置 should_exit）/面板退出/任务取消走同一条 finally 清理链，**按已创建资源逆序清理（#925 重排）**——停物理 ticker → 关 vision TCP → 关 robot TCP → 关 CAPTURE/面板预览两个 capture service（close 含工作线程 join，包 `asyncio.to_thread` 下放线程池，不阻塞事件循环）→ 停面板；uvicorn log_level=warning 压低防刷屏；日志用 stdlib logging（issue #449 摘除 embodied_agent.get_logger）
- `config/` — 配置子包（issue #527）：simulator.yaml 安装参数加载（mount）+ 端口/image_dir 默认值（settings）
- `config/mount.py` — 仿真器配置加载（`simulator.yaml` 唯一入口，顶层节白名单 camera/suction/collision/lighting/materials/render）：`ToolheadMount` 安装参数（ADR 0018）+ `CollisionLimits` 碰撞钳制阈值（票 06）+ `load_sim_config` 共享读/顶层校验 + 各节 loader；缺失取内置默认，未知键/非法 YAML/bool 伪装整数抛 SimulatorError 不兜底。**光照定义（#923/ADR 0025）**：`load_lighting_config()` 读 `lighting` 节（active/presets/wrist/shadow/pathtrace）→ LightingConfig（冻结 LightingDefinition + active）——预设表/腕部光参数/阴影贴图/PT 换算系数唯一真相源（原 JS 常量表退役，内置默认=原值搬迁）；presets 空表取内置、非空全量替换逐键校验；active 必须在表内解析（未知 id 启动即抛错，#923 前移校验）；只作 RenderState 启动初值，面板切换不写回 yaml。**渲染后端（#923 新 schema）**：`load_render_config()` 读 `render` 节（backend/webgl/optix）→ RenderConfig（backend∈auto/optix/webgl、webgl=WebGLRenderConfig(engine/pt_samples)、optix_profile 四档白名单）；旧顶层 engine/pt_samples 出现即拒绝（v1.0.0 不兼容删除）；缺省 webgl+pathtrace+16 采样+quality——#926 双闸对拍后缺省仍 webgl：自动契约/性能红线三档全过，但人工拟真闸发现 OptiX 缺任务卡内容，auto 放行由 #947 的函数级子票 #960→#955→#961 跟踪；steel/paper #956 与 PBR #959 是非阻塞后续。**材质（#752/#923）**：`load_materials()` 读 `materials` 节 {surface: 档案名}（白名单 MATERIAL_SURFACES 单一来源），完整校验在 render/materials.py。**写回**：save_toolhead_mount（camera/suction 十键）+ save_camera_distortion（畸变五键，校验单一来源=validate_distortion），ruamel round-trip
- `config/settings.py` — 端口/image_dir 默认值单点（issue #449）：`ROBOT_PORT_DEFAULT=8888` / `VISION_PORT_DEFAULT=8000` / `IMAGE_DIR_DEFAULT="./data/images"`，`SimSettings(BaseSettings)` 从 `.env` 实时加载 `ROBOT_PORT`/`VISION_PORT`/`IMAGE_DIR`（CLI 显式参数 > .env > 内置默认）
- `world/` — 世界数据模型子包（issue #527，纯 Python、无 I/O、无 asyncio）：entities/spring/errors 值类型 + world 聚合根 SimWorld + layout 默认布局工厂
- `world/entities.py` — dataclass 实体（ADR 0019 实体 = 引擎刚体的视图）：Block（六色 30mm 方块，含 z=底高与 3D 姿态，位姿由 SimWorld 从引擎投影回读）、Plate（托盘板一等实体：297×210×6mm 尺寸单一数据源，原渲染层 TRAY_BOARD_* 常量退役）、Tray（2×3 六槽托盘，持有 Plate）、TaskCard（任务卡 1/2）、Workbench（工作台刚体 + locked）、ToolHead（法兰 + 相机六参数安装偏移 + 弹簧参数/安装几何 SuctionSpring（引擎模型构建参数，非解析接触模型）+ light_on 灯光状态（**默认开**，DO_00 启动对齐根基，issue #763）+ pump_on 泵开关状态（issue #508，GRIP/RELEASE 写，吸取成功只由判定决定））。任务卡几何常量 CARD_HALF_X/Y、CARD_Z 随实体下沉（原渲染层常量，与 PLATE_* 同模式）
- `world/spring.py` — 吸盘弹簧参数 + 安装几何（ADR 0018 值类型，issue #444 票 04 引擎化后退役解析接触数学）：命名常量（rest_length=0.06 / max_compression=0.08、唇边直径 9mm、引擎刚度/阻尼/碰撞柱半高）+ `SuctionSpring`（参数 + 轴/安装点/无压缩尖几何派生）。**旧位姿感知接触解算（沿倾斜轴求压缩量）已由引擎弹簧滑块接管，参数映射写在本模块 docstring**（rest_length→滑块参考位姿、max_compression→行程限位、新增 stiffness/damping；**min_seal 密封门槛已退役（issue #508）**：吸附判定改为「引擎接触 + 投影圆包含」，压缩量不再是门槛，get_spring_compression 读数保留供展示）
- `world/errors.py` — 业务异常：SpringOverCompressionError（协议保留，引擎时代不触发）/ WorkRadiusExceededError（GripperBusyError / EmptyGripperError 已随泵开关模型退役，issue #508：GRIP=开泵、RELEASE=关泵全部幂等无异常）
- `world/world.py` — SimWorld：持有 PhysicsWorld（引擎是位姿/碰撞唯一权威）+ 坐标换算 + move_flange（驱动工具头 mocap 运动学体 + 弹簧沉降）/ **grip/release（泵开关模型，issue #508）**（grip = 开泵 + 立即评估一次吸附判定；release = 关泵（持有则解焊沉降落定）；泵开期间在 `SimWorld.step` 物理步进收敛点持续判定，判定+吸附收敛 `_evaluate_suction` 一处）/ `check_motion_collision`（运动碰撞钳制判定，预期内接触豁免 vs 碰撞，票 06）+ 种子化 randomize_layout（引擎内 3D 不重叠沉降）+ **重物化 rematerialize（issue #485）**（工具头安装参数运行时重建引擎场景）+ JSON 快照（对外字段一字不改，方块 x/y/yaw 由引擎 3D 位姿投影）+ `render_snapshot()` 世界渲染快照（#923：一次 `_state_lock`（RLock）内读引擎真值组装冻结值对象，`panel_view()` 序列化自它——同一组装无第二套路径；全部公开写入口与 snapshot/panel_view/render_snapshot 同锁读写，锁序 state→suction→PhysicsWorld 内部锁）+ **隐形围栏（issue #503）**（工作台边缘四堵 mocap 墙，恒启用、无开关，对方块/托盘板生效、工具头经 contype 隔离不受影响；`_sync_fence_to_engine` 随工作台位姿同步，写入点统一收敛到 `sync_entities_to_engine`）+ **姿态人工干预（issue #503）**（`right_block`/`right_all_blocks` 扶正——保持 XY 与中心 z、姿态写回直立彩色面朝上，持有中拒绝；`rotate_yaw(target, delta_deg)` 绕世界 Z 步进旋转——方块/托盘整板/任务卡，±5/±45° 两档 `YAW_STEP_STOPS`（issue #561 拆出 `validate_yaw_rotation` 前置校验 + `apply_yaw_delta` 任意小步施加原语 + `settle_yaw_rotation` 统一沉降（任务卡非物理实体跳过）——分步动画执行器逐小步复用、结束时一次沉降，每小步语义与一步到位等价，rotate_yaw 对外签名与语义不变））+ **托盘位姿写入 `set_tray_pose`（issue #549）**（骑板方块钢体随动——旧位姿三条件判定（非 GRIPPED + 板矩形内复用 `_rest_z_for_xy` + 底面贴板面 `TRAY_RIDE_Z_TOL`）读引擎 3D 位姿 → 相对托盘中心向量旋转 Δyaw 写回，翻倒保持翻倒、持有中不随动；托盘移动只 `_sync_plate_to_engine`，不需 `sync_entities_to_engine()` 整体重镜像与围栏同步）+ 拖拽钳制纯函数 `clamp_point_to_fence`（工作台局部系轴对齐正方形钳制，落点、对象半尺寸 → 钳后落点，前端复用同一语义）+ **`TABLE_HALF_EXTENT` 单一来源**（工作台渲染范围与围栏边界共用，定义在 `world/world.py`，renderer 内部 import 消费，panel_view geometry 表不变） + **布局应用 `apply_layout`（issue #507）**（吃 LayoutData 纯数据、无 I/O：持有中拒绝 → 写工作台/托盘/卡片字段 → 围栏与托盘板 `_sync_fence_to_engine`+`_sync_plate_to_engine` 重镜像（**不得调 sync_entities_to_engine**，避免方块从缓存重镜像成直立毁掉翻倒姿态）→ 方块 `physics.set_pose` 基系 3D 直写 → 沉降 RANDOMIZE_SETTLE_STEPS → 落槽 state 由 `tray.slot_at` 几何再推导）
- `world/coords.py` — 纯坐标变换单一实现（issue #869）：工作台局部系 ↔ 基坐标系纯 yaw 平面刚体变换纯函数（table_to_base / base_to_table / table_yaw_to_base / base_yaw_to_table / table_upright_quaternion / xy_within_square），SimWorld 坐标换算方法全部改委托本模块（同输入同输出、导入面零改动）；clamp_point_to_fence 本体留在 world/world.py（不复制）
- `world/layout.py` — 默认布局工厂 default_world()（参考真实拍照位反推）
- `physics/` — mujoco 3D 物理引擎封装服务对象包（issue #444，ADR 0019）：`PhysicsWorld`（程序化建模 `add_plane`/`add_box`、固定 dt 纯同步 `step()` 原语、位姿/速度读写、`weld`/`unweld` 约束、`contacts` 接触查询、工具头建模 `add_mocap`/`set_mocap`/`add_spring_slider`/`get_spring_compression`、清空场景重建 `clear_scene`（重物化支撑，保持对象身份）/`set_spring_compression`（恢复吸盘压缩量，与 get 对称）；**隐形围栏（issue #503）**：`add_wall`（mocap 运动学体 + 盒几何，撞不动）+ `add_box` 可选 `contype/conaffinity` 碰撞组——方块/托盘板传 conaffinity=3（位 0 台面/工具头 + 位 1 围栏墙），墙 `WALL_COLLISION=2` 只与位 1 互通，工具头/台面默认 (1,1) 不与墙接触，`WALL_SOLREF` 软接触撞墙不反弹飞出感）+ `PhysicsTicker`（常驻后台固定 Hz 步进薄驱动，默认不启动，由 runner 启动时 start；accumulator 累积余数对齐墙钟）。**引擎封装纪律**：mujoco 原生对象（MjSpec/MjModel/MjData）一律不进入包外签名与返回值，对外只暴露仓库自有类型（RobotPose / ContactReport），保证引擎可替换。**并发策略（03 票定稿，一把锁）**：PhysicsWorld 内部一把 threading.Lock 串行化 tick 步进与 set_pose/weld/set_velocity 及位姿/接触读操作，后台 tick 与调用方线程并发安全。`weld` 为软约束（整体平移相对位姿锁定到 ~1e-6，跨体传力拉扯有 compliance，solref 越硬越小；**参考位姿每次焊接显式计算** anchor+relpose 并重编译对准当前相对位姿，票 05 实测定稿）；`contacts` 报告接触点/法向/穿透深度/法向接触力（取舍与契约见 `physics/world.py` 模块 docstring）。**工具头建模（票 04，ADR 0019 决策 7）**：法兰 = `add_mocap` 运动学体（无几何、由 `set_mocap` 外部位姿驱动、不受动力学影响但其子体几何可推动/压迫其他刚体），吸盘 = `add_spring_slider` 弹簧滑块子体（沿吸盘轴滑动、携带圆柱碰撞体、关节带线性弹簧刚度/阻尼与行程限位）；接触默认刚度 DEFAULT_SOLREF=(0.005,1)（方块受压不沉陷）。纯 Python、无 I/O、无 asyncio
- `render/` — 渲染子包（issue #527）：camera 腕部虚拟相机 + SceneRenderer 抽象/照片命名（issue #404）+ 启动期分级后端选择（#925/ADR 0025）；实现 = render/webgl/ 的 WebGLRenderer（issue #752）+ render/optix/ 的 OptixRenderer（sidecar wheel 在仓库根 `native/simulator_optix/`，#924 交付 native deep module）
- `render/availability.py` — 能力探测结果值对象（#925）：`Availability`（available/code/reason/details 冻结值对象）+ 不可用码白名单常量（OptiX 侧 not_installed/no_driver/no_device/unsupported_arch/driver_too_old，WebGL 侧 playwright_missing/edge_missing/webgl2_missing/pathtrace_unsupported）；只描述环境能力——判可用后的构造/prepare/出图失败是后端故障必须抛错，不得伪装成不可用降级（ADR 0025 决策 2）
- `render/optix/` — OptiX 后端子包（#925；import 本包即依赖 `simulator_optix`，selection 懒导入引用）：`available.py::optix_available()` 消费 wheel 公开 probe_runtime，按**结构字段**分类（cuda_driver_api 空=no_driver / compute_capability 空=no_device / 非 12.0=unsupported_arch / driver CUDA 接口 <12=driver_too_old），坏 wheel/ABI/异常/非法数据抛 SimulatorError，不构造 renderer、不读 OPTIX_ROOT/CUDA_PATH；`params.py` 是 snapshot→native 描述唯一映射（static_scene_desc_from_snapshot 网格基元 cube/quad/prism + 材质目录；frame_desc_from_snapshot 实例摆位与 JS scene 摆位同构、相机 u/v/w×tan 半角、光照语义映射主光面积光/环境渐变/腕部点光换算系数同 PT、sRGB→线性、六色表与 entities.js COLOR_RGB 锁同源；相机盒不进场景——native 无背面剔除、WebGL 由 FrontSide 裁剪同观感；快照非零畸变在 adapter 侧经 cv2.undistortPoints（OpenCV 惯例逆变换）构造源采样图 cv2.remap 后处理，方向与 project_camera/GLSL 一致（#926，按内参+系数缓存采样图、零畸变直通）；材质 metalness/roughness/纹理仍不进 native——任务卡内容与 auto 放行由 #947/#960/#955/#961 跟踪，steel/paper 归 #956，PBR 归 #959）；`renderer.py::OptixRenderer(SceneRenderer)` 构造只解析命名档并建 NativeRenderer，prepare 转静态场景+同 snapshot 预热一帧，render 逐帧转换直出 BGR（材质档案变化自动重 prepare——SBT 烘焙，光照是逐帧参数无需重建），render_jpeg 沿用基类 cv2 编码，close 幂等
- `render/selection.py` — CAPTURE 渲染后端启动期选择唯一入口（#925）：`select_capture_renderer(config, page_url, initial_snapshot, probes=, factories=)` 按候选链（backend=optix/webgl 严格单档、auto=OptiX→webgl pathtrace→raster 分级）探测→构造→prepare，返回**已 prepare** adapter；严格档 unavailable 立即 SimulatorError 不降级、auto only-unavailable 才降级（错误逐档列出）、probe 可用后构造/prepare 失败原样抛（先 close 半初始化 adapter）不试下一档；默认依赖真实 optix_available/webgl_available/OptixRenderer/WebGLRenderer（webgl 探测在选择器内绑 page_url 成 (engine) 单参形态），测试注入 probes/factories（工单注入面）；运行期无切换 API，改配置重启生效
- `render/webgl/available.py` — WebGL 能力探测（#925）：`webgl_available(page_url, engine, launch_args=None)` 经 HeadlessBrowser 拉临时出图页读 `window.__renderCapabilities`（capture.js 页面加载时探测 WebGL2/浮点扩展/renderer 字符串）后完整关闭；pathtrace 只探硬件（SwiftShader 物理排除——软件渲染一帧分钟级）、raster 硬件 WebGL2 不可用再以 `SWIFTSHADER_LAUNCH_ARGS` 重探（SwiftShader 只进 raster）；显式 launch_args 时单次探测（测试用）；Edge 缺失→edge_missing、页面故障/能力对象结构非法→SimulatorError
- `render/camera.py` — 腕部虚拟相机（issue #404）：针孔内参（3072×2048 对齐真机 VM 出图、水平视场角 60°（真机 HFOV 未实测暂按假设）、命名常量可配，issue #640；焦距与 AppConfig.camera_focal_px 默认值成对）+ 镜头畸变五系数（k1/k2/p1/p2/k3，OpenCV 惯例，默认全 0 无畸变，issue #504，对齐真机链路不纠畸变现状 vision #142）+ 法兰安装外参（光心=法兰位置+R_flange·(dx,dy,dz)，相机姿态=法兰姿态∘安装姿态角 (rx,ry,rz)（rz 为绕法兰安装轴的物理安装转角、全角度合法，issue #533），ADR 0018 六参数；朝下姿态无安装姿态角时光轴指基系 -Z）+ project_camera（相机系点→像素，畸变数学单一来源——渲染侧经 #795 GLSL 后处理按同一数学模型逐像素应用（scene/distortion.js），webgl 语义测试对拍锁定）/project/to_camera 投影 + CameraFrame（#923）：`frame_from_world_snapshot` 从世界快照冻结工具头值生成一帧相机参数（外参数学与 view_from_toolhead 同一实现 `_view_from_parts`，禁止复制公式）；`view_matrix_from_camera_view` 矩阵组装唯一实现（#923 自 webgl/protocol.py 迁入）
- `render/renderer.py` — 渲染 seam 抽象与照片命名（issue #404/#752；#923/ADR 0025 改接口）：`SceneRenderer` 吃不可变 `RenderSnapshot`——`prepare(snapshot)`（默认空操作；adapter 初始化与预热，错误原样抛出=后端故障不降级）、`render(snapshot)`（抽象，BGR uint8）、`render_jpeg(snapshot)`（默认 render 后 cv2 编码，直接出 JPEG 的 WebGL 管线整体覆盖）、`close()`（幂等）。**adapter 零渲染参数状态**：旧 lighting/wrist_light/materials/distortion 属性及 set_*() 已随 RenderState 收口删除（#923）。`capture_filename()` 真机命名
- `render/materials.py` — 材质档案目录（#923）：`MaterialProfile` 冻结值对象（glTF metallic-roughness，payload() 产出 JS 消费结构、baseColor 已转 int）+ `load_material_catalog(root)`（目录扫描+完整校验唯一实现——原 JS parseProfile 职责迁入）+ `MaterialCatalog.profile(surface, name)`（激活校验：不存在/跨组错配抛 SimulatorError）/`available()`（{surface: [档案名]} 稳定排序）；MATERIALS_DIR 单一来源（web 静态路由 import 消费）
- `render/snapshot.py` — 渲染快照值对象（#923/ADR 0025）：`WorldRenderSnapshot`（世界冻结读数，`as_view_dict()` 产出与 panel_view 同构载荷——序列化单一实现）+ `CameraFrame`（一帧相机参数：尺寸/内参/view_matrix + native 所需 eye/u/v/w）+ `RenderSnapshot`（world+camera+lighting+wrist_light+materials+distortion 冻结帧描述；lighting_payload() 出图光照载荷）；值对象只描述结构，不做 I/O/配置加载/adapter 选择
- `render/state.py` — RenderState（#923/ADR 0025 渲染参数唯一运行态）：环境光档 active id、{surface: 档案名}、畸变五系数；`view()` 冻结只读视图（面板 GET/回显唯一读点，lighting/materials/distortion payload 组装）、`set_lighting/set_material/set_distortion`（Python 校验后原子替换——未知预设 id 当场抛错，不再放行等 JS 出图报错）、`snapshot(world, camera)`（持 state 锁内调 world.render_snapshot，锁序 state→world，返回前释放全部锁——渲染期间世界继续运行）；`available_materials()`/`catalog_payloads()` 委托 MaterialCatalog。腕部光**开关**不在此（真值 = world.toolhead.light_on，DO_00 协议为源）
- `render/capture.py` — CaptureService（#923：vision/panel 的外部 deep module）：依赖全构造注入（world/state/camera/renderer，不建 adapter 不做后端选择）；`prepare()` 构造首份快照喂 renderer.prepare（ADR 0025 对外就绪硬条件）、`render()/render_jpeg()` 每次原子构造新快照出图、`close()` 委托 renderer
- `render/webgl/` — WebGL 出图子包（issue #752；#923/ADR 0025 改造）：`WebGLRenderer(SceneRenderer)`（构造只剩 page_url/engine/pt_samples/capture_timeout_ms——分辨率/光照/材质/畸变每帧从 RenderSnapshot 直传，renderer 零渲染参数状态；`prepare(snapshot)` 启动浏览器+一次目标模式预热（错误原样抛出）；render_jpeg 懒启动兜底 + `CapturePayload.from_snapshot` 组装）经 CDP 向出图页要图；`HeadlessBrowser`（browser.py）常驻 headless Edge（playwright channel="msedge"、专属工作线程持有同步 API、懒启动临界区 _start_lock 串行化、playwright 缺失构造抛 SimulatorError；#925 新增只读 `launch_args`（硬件路径空列表，SwiftShader 探测注入启动参数）与 `evaluate(expression)`（读 JS capability 等一次性求值，与 capture 同队列线程化））；`protocol.py` CapturePayload（from_snapshot：快照字段全量直传——view=as_view_dict、lighting=active 预设完整定义+shadow/pathtrace、wrist 参数+开关、materials 完整档案、distortion；出图页 JS 幂等消费全量载荷零状态）
- `motion/` — 运动执行器子包（issue #527）：五档时长/插值/碰撞钳制/STOP/串行锁，deep module（issue #481）
- `motion/motion_executor.py` — **运动执行器（issue #481，deep module）**：容纳全部运动语义——五档运动档案 `MOTION_PROFILES` 与时长模型（线距离/末端速度 与 姿态变化/关节速度 取大者，`time_scale` 只压缩墙钟）、约 20Hz 插值步进把插值位姿（位置线性 + 四元数 slerp，模块内最小实现）写入 SimWorld、**碰撞钳制（票 06）**（每步 move_flange 后调 `SimWorld.check_motion_collision`，碰撞回退到碰撞前最后无穿透位姿并回 `MotionOutcome(status="clamped")`，超限信息随 `collision.over_limit` 透出）、STOP 与运动串行锁。接口：`async move_to(target, gear) -> MotionOutcome{completed|stopped|clamped|out_of_radius, final_pose, collision?}` + `stop()`（运动外幂等，不影响后续运动）；工作半径预检在 move_to 内（越界 → out_of_radius）；`time_scale`/`step_hz` 为构造参数。TCP 与未来面板（#457）复用同一执行器实例
- `net/` — 仿真 TCP 服务端子包（issue #527）：robot_server（机械臂，issue #405）+ vision_server（视觉，issue #406）
- `net/robot_server.py` — 仿真机械臂 TCP 服务端**薄 adapter**（issue #405 + #481）：与 robot/client.py 全协议兼容（LF 一问一答，覆盖客户端命令集 MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES；STOP 为仿真侧扩展命令，#75 起 Agent 已不发，生产客户端无 STOP）；运动命令解析后调 `MotionExecutor.move_to`，把 `MotionOutcome` 映射回协议串——completed/clamped → `OK`（**ADR 0019 决策 5：碰撞钳制永不回错误码**）、stopped → `ERROR,STOPPED`、out_of_radius → `ERROR,IK_FAIL`；超限碰撞（穿透/力超 `simulator.yaml` `collision` 节阈值）只写 sim 内部日志（双方实体/量值/仿真时间），不进任何协议响应；GRIP/RELEASE/LIGHT/GETPOSE 留在本层走 SimWorld；错误映射：参数→BAD_ARGS、挡位→BAD_SPEED_GEAR；`SPRING_OVERTRAVEL` 为**协议保留字段，引擎时代不再触发**（旧解析弹簧过压缩由引擎行程限位承担，弹簧压满纳入钳制截停回 OK，异常类保留仅供防御捕获）；**GRIP/RELEASE 泵开关（issue #508）**：GRIP=开泵（泵开期间持续判定自动吸附）、RELEASE=关泵（持有则放下），均幂等恒回 OK（吸没吸到由视觉复测/快照 holding 暴露）；**LIGHT_ON/LIGHT_OFF 腕部光联动（#795 双光源模型；原 #763 整档联动演进）**：写 `world.toolhead.light_on` 后调可选构造参数 `on_light_change(light_on)` 回调（runner 闭包据此对 CAPTURE + 面板预览两个渲染器同步 `set_wrist_light`——只切腕部光层、不动环境光档，双光源模型 #795；缺省 None 不联动、协议行为不变——渲染器不进 net 层，同 motion_executor 注入先例 #481）；`create_robot_server(world, host, port, time_scale=...)` 工厂签名不变、内部自建执行器（既有测试零改动），runner 显式构造 `MotionExecutor` 注入（#457 复用同一实例）+ `on_light_change` 回调注入（#763）；**命令注册表（issue #870）**：`_handle_command` 无命令 if 链——运动命令经 `_MOTION_SPECS`（`_MotionSpec`：参数个数 + 纯函数 parse）解析后调执行器，非运动命令（GRIP/RELEASE/LIGHT/GETPOSE/GET_MOTION_PROFILES/STOP）经 `_SIMPLE_HANDLERS` 直接分发，新命令接入 = 一条表项
- `net/vision_server.py` — 仿真视觉 TCP 服务端（issue #406；#923 薄 adapter）：VmClient 全协议兼容（CRLF 一问一答）；CAPTURE 调注入的 `CaptureService.render_jpeg()`（快照由深模块原子组装，本层不构造快照/相机/renderer），以 capture_filename() 真机命名写 image_dir（保留最新 50 张删最旧），回 `SUCCESS;0;CAPTURE;`；PING 与一切未知/颜色命令回 `ERROR;0;<CMD>;`；capture_fail 故障注入回 FAILED 不写图；渲染放线程池（asyncio.to_thread——WebGL 阻塞等待 headless 浏览器且出图页需访问面板 API）；`create_vision_server(capture, image_dir, host, port)` 工厂（出图服务由调用方注入）
- `store/` — 布局存档存取服务对象子包（issue #527）：layout_store，唯一文件 I/O 层（issue #507）
- `store/layout_store.py` — **布局存档存取服务对象（issue #507，唯一文件 I/O 层）**：`LayoutStore`（root 默认 `data/sim_layouts/`，测试可注入 tmp_path）把 SimWorld 静止世界快照 ↔ `data/sim_layouts/<布局名>/`（layout.yaml + 卡片图片文件 `card<slot>.<ext>`）；`snapshot`（引擎真值，方块 `block_pose` 基系完整 3D 位姿，持有中抛「先放下再保存」）+ `save`（同名覆盖：rmtree 重建 + yaml.safe_dump + 图片字节 + 写 last 指针）+ `load_data`（严格校验：非法 YAML/未知键/bool 非数/颜色非法/卡片缺 slot 重复 → SimulatorError 带路径）+ `apply`（调 `world.apply_layout` 纯数据应用 + 刷新 last）+ `list_layouts`（无 layout.yaml 的残档不列出）+ `delete`（删 last 指向则清指针）；last 指针 `last.txt` 记录最后保存/载入的布局名（read/write/clear）。**分层**：文件读写只住本模块，`SimWorld.apply_layout` 只吃 LayoutData 纯数据（世界层无 I/O）。`sniff_image_ext` 魔数嗅探是全仓库唯一实现（web 的媒体类型映射基于它，禁止第二份）；`_NAME_RE` 命名白名单（中英文字母/数字/`-`/`_`，1-32，save/load/delete 统一校验防路径穿越）
- `web/` — 仿真 Web 面板（issue #407 + #457）：`create_panel_app(world, renderer, executor=None, layout_store=None, capture_renderer=None)` FastAPI 组合根（构造 PanelContext + 注册 `web/routes/` 6 域路由 + SimulatorError 全局 handler + `/materials/` 与 `/` 静态挂载；REST 快照/裁判操作/机械臂控制/场景锁 + 腕部相机 JPEG，V1 轮询不上 Socket.IO）+ 无构建 three.js 静态前端（观察窗/拖拽裁判/随机/重置/锁定/任务卡上传/**机械臂控制区/场景锁定键/布局存档区/环境光档下拉/表面材质下拉/镜头畸变调参区**）；**渲染统一（issue #752）**：3D 场景骨架/实体构建/摆位/出图收敛到 `static/scene/` 模块（index.js 的 createScene/applyView/renderCapture（**renderCapture 按 payload.engine 分支：pathtrace 懒建 PT 引擎（动态 import）、光栅走统一「收尾→畸变」链；投影矩阵设置后必须同步 projectionMatrixInverse——PT 用逆矩阵反推视线，不同步会停在初始 55° 视场**）+ entities.js（六色 RGB 单一颜色源；**方块 = 组形态：白色哑光本体 Box（单材质）+ 局部 +Z 彩色贴纸面片（抬 0.1mm 防 z-fighting），拖拽语义 userData.drag 挂组、面板射线递归命中后向上归一到组**——issue #503 彩色面绑定局部 +Z 物理面语义不变，拆组因多材质网格会让路径追踪场景合并器材质索引错位，是两引擎共用的唯一正确形态；本体侧面白化 0xf0f0f0（主会话对照 degamma 参照图定稿），#742/#752 PR-3）+ card_texture.js + camera_math.js（相机矩阵纯逻辑，node 单测）+ **lights.js（双光源模型 #795：环境光档预设表 LIGHTING_PRESETS（default 标准顶光/dim 压暗/ambient_only 残余环境光，唯一数据源）+ 腕部光 WRIST_LIGHT 参数/attachWristLight 挂工具头相机盒/applyWristLight 开关——腕部光 DO_00 协议独占）** + **distortion.js（镜头畸变 GLSL 后处理，#795：OpenCV 五系数反向不动点迭代逐像素扭曲采样，与 camera.py project_camera 同一数学模型，全零走直通；重构为 ensureTarget + warpToCanvas 两半段供统一出图链串联）** + **materials.js（表面材质档案消费：档案校验（含 surface 归组字段与可选 texture 纹理族键）/MeshPhysicalMaterial 工厂/applyMaterials 归属校验（档案声明纹理族时经 textures/ 注册表动态 import 挂贴图，族名非法抛错），不静态 import three、THREE 经依赖注入保持 node 可测，#742/#752 PR-3）** + **pathtrace/（路径追踪出图引擎）：index.js（WebGLPathTracer 单发出图编排：stableNoise 确定性噪点/编译闸 triggerAndWaitCompile/腕部光开·关双变体预热）、lights.js（PT 光配装：环境光层→GradientEquirectTexture IBL、主光→ShapedAreaLight 矩形面积光（0.5m 见方连续半影软阴影），换算系数 ENV_INTENSITY_SCALE=0.65 / KEY_INTENSITY_SCALE=6.5，预设表仍是 lights.js LIGHTING_PRESETS 不复制第二份）、post.js（glslSmartDeNoise 智能降噪 pass）** + **textures/（程序纹理族：prng.js 确定性噪声基元/paper.js 纸纹理+粗糙度扰动图/steel.js 喷漆钢板 albedo+橘皮法线图/grain.js 方块细颗粒/tray_print.js 托盘槽位同心方环打印纹 decal（trayRingLayout 版式纯函数，与 applyView 槽色块摆位同变换）+ index.js 纹理族注册表 TEXTURE_FAMILIES=["paper","steel"]+surfaceMaps/blockGrainMaps+缓存，动态 import 保持 node 可测）** + **post/finish.js（镜头收尾 pass：暗角 12% 角部衰减 + 固定模式颗粒 ±0.003 线性域，两引擎共用）**，面板页与出图页共用；托盘打印纹 decal 由 applyView 首帧实体构建后经 buildTrayPrintDecal 挂 trayGroup（真机托盘 = A4 打印纸形态）），另有 `capture.html`/`capture.js` 出图页（无 UI，暴露 window.__ready/__capture(payload)→base64，由 WebGLRenderer 的 headless Edge 加载出图）；**环境光档（#795 双光源模型；原 #747/#752 PR-2 整档光影模式拆分）**：`GET/POST /api/render/lighting`——GET 返回当前环境档 `{"preset": <id>}`（来自渲染器实例属性）；POST `{preset}` 对 **CAPTURE 与面板预览两个渲染器同步 set_lighting**（capture_renderer 由 runner 注入，与 vision_server 同一实例；缺省 None 只切 renderer），返回新值；非法 body（缺字段/非字符串）422、空串 400；**未知预设 id 不在 Python 校验**（预设表唯一数据源在 lights.js，未知 id 在下次出图时由 JS 抛 SimulatorError，不静默回落）；**切换只动环境光层、不写回 simulator.yaml**（lighting 节只作启动初值）；**腕部光层面板只读**：开关唯一源 = DO_00 协议（on_light_change 回调切两渲染器 set_wrist_light），面板/API 无写入口；当前环境档按 #457 scene_locked 先例由 app 层附加到面板视图载荷（`lighting` 字段），腕部光开关同样附加（`wrist_light` 字段）供 3D 观察窗同步，前端轮询后与本地比较、变化则 `applyLighting`/`applyWristLight` 即时同步面板场景；面板 UI 环境光档下拉选项从 `Object.keys(LIGHTING_PRESETS)` 读（前端同源，不硬编码第二份清单），label 文案/载荷组装在 panel_logic.js 纯逻辑（node 单测）；**表面材质（#742/#752 PR-3）**：`GET /api/materials` 返回 `{"surfaces": {<surface>: {"active", "available"}}}`（available 按档案 `surface` 字段归组——目录即唯一数据源不硬编码清单，桌面只见桌面三档/托盘只见托盘一档、跨组档案不混入，坏档案（读取失败/surface 非法）抛 SimulatorError；active 来自渲染器实例属性）+ `POST /api/materials/activate` `{surface, material}` 对 CAPTURE 与面板预览两个渲染器同步 set_materials（缺字段/非字符串/未知 surface/档案不属于该 surface（含跨组）一律 422 不兜底；surface 白名单服务端单一来源 mount.MATERIAL_SURFACES）；FastAPI 把 `simulator_materials/` 挂为静态路由 `/materials/`（入库目录缺失抛 SimulatorError——仓库损坏不兜底）供 JS fetch 档案（materials.js 按需 fetch + 缓存 + 归属校验（档案 surface 须与应用目标一致，错配抛错），实际材质在下次出图时经 CapturePayload.materials 由 JS 应用、面板页经视图载荷 `materials` 字段轮询后 applyMaterials 即时生效）；**切换不写回 simulator.yaml**（materials 节只作启动初值，同 lighting 口径）；面板 UI 桌面材质下拉 #materialSelect（选项 = GET available 逐档 fetchProfile 取 label 组装，前端不硬编码第二份清单；托盘单档暂不出下拉，API 能力留位），载荷组装在 panel_logic.js 纯逻辑（node 单测）；**镜头畸变调参（#795）**：`GET /api/camera/distortion` 回显当前五系数 `{"k1","k2","p1","p2","k3"}`（渲染器实例属性；无畸变能力渲染器各键 null）+ `POST /api/camera/distortion`（五系数全量，对 CAPTURE 与面板预览两个渲染器同步 `set_distortion`，下次出图经 CapturePayload.distortion 全量直传由 GLSL 后处理生效；缺字段/非数值 422；只改运行态不落盘）+ `POST /api/camera/distortion/save`（`save_camera_distortion` 把当前运行态五系数写回 simulator.yaml camera 节，ruamel round-trip 保留注释/其他键；无畸变能力渲染器 409）+ `POST /api/camera/distortion/reload`（从 simulator.yaml 重读系数重置运行态——文件缺失/键缺省 → 全零、文件损坏 409）；面板「镜头畸变」调参区 `#distortionPanel` 五数值输入逐参数注释（panel_logic.js `DISTORTION_PARAMS`，改动即 POST 生效），「保存到 simulator.yaml」/「重置为文件值」按钮显式持久化与回读；**重置走重物化（issue #485）**：`POST /api/reset` 调 `SimWorld.reset_to_default()`（从 default_world() 状态重物化，布局回默认 + 安装参数一并还原，世界对象身份不变）；**面板内部视图通道（issue #482）**：`GET /api/panel/view` 直出 `SimWorld.panel_view()`（引擎真值含 z/四元数，与对外 snapshot 并行），裁判 POST 返回体统一切为视图载荷，前端纯渲染 + 事件回传（不自建平行世界模型）；**机械臂控制（issue #457）**：`POST /api/arm/jog`（axis/dir/step/gear，点动相对当前法兰：平移 mm、旋转 ° ROTATE_REL 同口径 RPY 增量 Z-Y-X 序叠加，运动中再发命令经执行器锁排队）与 `POST /api/arm/goto`（XYZ 米 + RX/RY/RZ 度，固定 FAST 挡）经注入的 `MotionExecutor`（与 TCP 通道复用同一实例，浏览器不模仿 TCP 协议，协议零改动）；**场景锁定键（issue #457）**：`POST /api/scene/lock` / `GET /api/scene/lock` 会话态内存锁（重启回默认不锁），锁定后拖拽类端点（blocks/tray/cards/workbench move）返 409，机械臂端点不受限（锁场景不锁臂），与 workbench.locked 两级叠加，锁由 app 层附加到面板视图载荷（`scene_locked`，不放 world 层）；**工具头安装参数调参（issue #469）**：`GET /api/toolhead/mount` 回显当前十参数（camera/suction 两节，滑块回显源；camera.rz 安装转角 issue #533）+ `POST /api/toolhead/mount`（全量或部分；吸盘参数 → `world.rematerialize`，相机参数 → 字段直写；`MotionExecutor.busy` 时 409 运动中拒调；非法吸盘倾角 422）+ `POST /api/toolhead/mount/save`（`save_toolhead_mount` 写回 simulator.yaml）+ `POST /api/toolhead/mount/reload`（重读文件重置运行态，吸盘同样走 rematerialize）；**前端纯逻辑抽层（issue #487）**：拖拽交互中不依赖 three.js 的部分（抓取偏移/#443 z 保持/submitLocal/冻结 epoch 判定）抽至 `static/panel_logic.js`，node 内置 test runner 单测覆盖（见下「测试」段），app.js 启动装配 + controllers/ 分区（observers/drag_select/arm_panel/mount_panel/render_controls/panel_actions/layout_panel），事件监听 → 调纯逻辑 → 摆场景对象落在各控制器，panel_logic.js 纯逻辑仍由 node 单测覆盖；issue #457 后机械臂控制与场景锁纯逻辑（步长选择/点动直达载荷/拖拽允许判定 canDrag）同归 panel_logic.js 单测；**泵音独立件（issue #871）**：`PumpAudio`（Web Audio 三节点 + 首次手势解锁）与 `applyPumpSound`（判定走 panel_logic `shouldRunSuctionPump` 单一实现，不复制）独立至 `static/pump_audio.js`，app.js 只 import + 保留播停调用点；**控制器分区（issue #872）**：app.js 收窄为启动装配（构建 scene → 建 PanelState → 逐件 `init(state, deps)` → 启动两轮询间隔 → animate），交互逻辑按注释分区拆至 `static/controllers/`（observers 轮询+视图→面板 UI 更新/postJson/postView 共享件、drag_select 拖拽+点选+选择面板+随机重置+锁定、arm_panel 机械臂点动直达读位姿、mount_panel 工具头调参、render_controls 灯光材质下拉 change+畸变调参、panel_actions 吸盘扶正步进+面板消息、layout_panel 布局存档，每件 `export function init(state, deps)`，deps 传 scene 与跨控制器回调），共享轮询状态 latestView/currentLighting/currentWristLight/currentMaterials 收敛至 `static/panel_state.js` 的 `createPanelState()`（各控制器读写同一实例），拖拽冻结/epoch、点选、调参状态（mountValues/distortionValues）等留在各自控制器模块内；**吸盘按钮与姿态人工干预（issue #503/#508）**：`POST /api/panel/grip`/`release` 直接调 `SimWorld.grip()/release()`（与 TCP GRIP/RELEASE 同一底层实现——GRIP=开泵、RELEASE=关泵，面板 adapter 零抓放语义），返回 `{ok, holding, pump_on}`（ok 恒 True——开关动作不会失败；holding 可为 null）；`POST /api/panel/right_block`（color）/`right_all_blocks` 调 SimWorld 扶正；`rotate_yaw`（target + delta_deg）改经 YawAnimator 分步动画（见本条目末「旋转步进过程动画」）；**拖拽钳制**：blocks/tray/cards move 端点落点一律钳到围栏内（`clamp_point_to_fence`），工作台自身拖拽不钳制；扶正/yaw 步进与拖拽同受场景锁约束，被拒（持有中/场景锁定/未知目标/非法档位）返回 `ok:false + reason`（HTTP 200 结构化载荷，不抛 500），吸盘按钮是机械臂操作不受场景锁限制（锁场景不锁臂）；three.js vendor 已入库（git 跟踪），获取方式见 `web/README.md`；uvicorn 启动归 `runner.py`（issue #408），默认端口常量 `PANEL_DEFAULT_PORT=8090`；**布局存档端点（issue #507）**：`GET /api/layouts`（names + last）+ `POST /api/layouts/save` `{name}`（持有中 ok:false + 原因；executor.busy 运动中 409）+ `POST /api/layouts/load` `{name}`（场景锁/运动中 409；未知名 404；持有中/损坏 ok:false + 原因）+ `POST /api/layouts/delete` `{name}`（未知名 404），经注入的 `LayoutStore`（缺省自建指向 `data/sim_layouts/`，runner 传同一实例）；保存/删除不改世界状态不受场景锁约束，载入是场景级重摆与拖拽同受锁约束；**旋转步进过程动画（issue #553/#561）**：`POST /api/panel/rotate_yaw` 经 web 层 `YawAnimator` 分步推进（恒角速度真实推进、返回即到位、被打断的旧请求回 `interrupted:true`，动画中再点打断续转），场景级/对象级写入端点（拖拽提交/随机/重置/载入布局/扶正/重物化调参）写世界前先 `yaw_animator.stop_and_wait()` 令在途动画让位，吸取/释放与动画共存（持有中方块每小步被随动排除）
- `web/routes/` — 仿真 Web 面板路由子包（issue #868）：app.py 单工厂拆出的 6 域路由，每域一个 `register_xxx_routes(router: fastapi.APIRouter, ctx: PanelContext) -> None`（ctx 为 app.py 组合根构造的共享上下文）；端点归属：`scene.py`（视图/画面/裁判拖拽/随机重置/任务卡/场景锁，14 端点）、`layouts.py`（布局存档，4 端点）、`render.py`（环境光档/表面材质/镜头畸变，8 端点）、`panel.py`（吸盘按钮/扶正/yaw 步进，5 端点）、`arm.py`（机械臂点动/直达，2 端点）、`mount.py`（工具头安装参数，4 端点）；HTTP 面与拆分前一字不差（既有测试零改动）；符号经定义模块全路径导入，`__init__.py` 纯 docstring 声明（issue #530 无门面惯例）
- `web/yaw_animator.py` — 旋转步进动画执行器（issue #553/#561，面板观感服务对象）：把一次 yaw 步进（±5°/±45°）拆成若干小步、按恒角速度（`YAW_ANIM_SPEED_DPS`=90°/s + `YAW_ANIM_MIN_DURATION`=0.15s 下限，构造参数可调；`YAW_ANIM_STEP_HZ`=30Hz ≥ 2× 轮询）逐小步**真实推进**世界——中间帧即真实状态（10Hz 轮询逐帧呈现，agent 中途拍照可见自洽半程位姿），骑板随动经 `SimWorld.apply_yaw_delta` → `set_tray_pose` 唯一实现每小步维持，动画结束后经 `SimWorld.settle_yaw_rotation` 做一次统一沉降（沉降语义单一源，终态与原子 rotate_yaw 等价）；打断续转 = 每个打断请求（新 `rotate`/`stop_and_wait`）自增停止代际并唤醒在途（在途者当前小步后退出、回 False），已排队未开播的旋转被更新请求超越代际时进锁即让位不开播（防「排队旋转清事件开播、把后到的场景写入挡在锁外」竞态），串行锁保证在途者退出后新动画才从**当前真实 yaw** 启动；`stop_and_wait` 供场景级/对象级写入端点前置让位；吸取/释放与动画共存；模式仿 motion_executor「停止事件 + 墙钟步进 + 串行锁」，SimWorld 保持纯同步（动画住 web 层，world 子包无 asyncio 纪律不变）
## 一键启动

```bash
embodied-sim [--host 0.0.0.0] [--robot-port 8888] [--vision-port 8000] [--panel-port 8090]
             [--seed N] [--image-dir PATH] [--time-scale 1.0] [--capture-fail]
```

- 端口/image_dir 默认值取自 SimSettings（`.env` 实时加载，与真机默认一致）；`.env` 只需把 `ROBOT_HOST` / `VISION_HOST` 改为 `127.0.0.1` 即完成对接，然后正常 `embodied-agent serve`。
- 面板地址 `http://127.0.0.1:8090`（观察窗 + 裁判操作）；`--seed` 同种子完全复现布局与渲染噪声；`--time-scale` 加速运动墙钟；`--capture-fail` 故障注入。
- 工具头安装参数（相机六参数偏移/姿态角（含安装转角 rz，issue #533） + 镜头畸变五系数 k1/k2/p1/p2/k3（默认全 0，issue #504；#795 起面板「镜头畸变」区实时调参 + 保存写回 simulator.yaml）、吸盘下垂/倾角/静止长度）从仓库根 `simulator.yaml` 加载（ADR 0018；缺失取内置默认）；**面板实时调节 + 显式保存写回（issue #469）**——面板滑块/数值输入调运行态即时生效不自动落盘，「保存」按钮写回 YAML（ruamel 保留注释）、「重置为文件值」重读；不进 `.env`（与真机共读防污染）、不走 CLI。
- **环境光档/表面材质启动初值（#795/#747/#742）**：`simulator.yaml` 的 `lighting:` 节（`preset:` 键 = lights.js 环境光档预设 id：default 标准顶光 / dim 压暗 / ambient_only 残余环境光）与 `materials:` 节（`table:`/`tray_board:` 键 = `simulator_materials/` 档案名）只作环境光层/材质启动初值注入两个 WebGLRenderer；运行期经面板 API 切换（只动环境层、不写回 yaml）。材质档案本体在仓库根 `simulator_materials/*.json`（glTF metallic-roughness，经 `/materials/` 静态路由由 JS 消费）。**DO_00 腕部光联动（#795 双光源模型；原 #763 整档联动演进）**：腕部光开关启动初值 = `world.toolhead.light_on`（默认 true，无 yaml 入口），`LIGHT_ON`/`LIGHT_OFF` 协议命令对两个渲染器同步切**腕部光层**（`set_wrist_light`，不动环境档）；面板/API 切环境档不回写 light_on（反向不打通）。
- **布局存档自动恢复（issue #507）**：启动自动恢复最后保存/载入的布局（`data/sim_layouts/<布局名>/`，含卡片图片；面板可多份命名保存/载入/删除）；无存档或存档损坏 → 警告日志 + 回默认布局。存档目录 `data/` 已 gitignore，不进 git。
- Ctrl+C 优雅退出：三件套全部关闭、端口释放。

## 坐标约定

严格遵守 `docs/design/coordinate-system.md`：

- 基坐标系原点在基座中心底面 (0,0,0)，单位米；法兰位姿复用中立底座 `robot_protocol.pose` 的 RobotPose（四元数 qw,qx,qy,qz），法兰朝下工作姿态 `(0,1,0,0)`。
- 工作台位姿（x, y, yaw）在基坐标系；方块/托盘/任务卡位姿全部挂**工作台局部系**。
- 局部系 ↔ 基系为纯 yaw 平面刚体变换（`SimWorld.table_to_base / base_to_table`），yaw 逆时针为正。

## 关键语义

- **实体 = 引擎刚体的视图（ADR 0019，issue #444）**：SimWorld 持有 PhysicsWorld（场景 = z=0 台面 ground plane + 托盘板 Plate 刚体 + 每方块一刚体），引擎是位姿与碰撞的唯一权威。实体缓存的 x/y/yaw/z（工作台局部系 + 底高）由引擎 3D 位姿投影：写入路径（裁判拖动 `set_block_pose` / release 前 / randomize）镜像到引擎 `set_pose`；读取路径（snapshot / renderer / grip 判定）从引擎投影回读；被吸方块的随动由引擎 weld 约束承担（票 05，无手工簿记）。工作台 x/y/yaw 变化会改变「工作台局部系 ↔ 基系」变换，须调 `sync_entities_to_engine()` 整体重镜像。坐标系约定见 docs/design/coordinate-system.md。
- **Plate 托盘板一等实体**：尺寸（297×210×6mm）单一数据源在 `entities.py` 的 `Plate`（`PLATE_HALF_X/HALF_Y/THICKNESS`），Tray 持有 Plate；renderer 读实体，渲染层 `TRAY_BOARD_*` 常量退役（ADR 0019 决策 9）。板与托盘同位姿（工作台局部系 x/y/yaw）。
- **弹簧（引擎化，ADR 0018 参数语义保留，issue #444 票 04）**：吸盘经沿轴向柔性关节（`add_spring_slider` 弹簧滑块）挂在法兰下——下压时接触力随压缩量增大（stiffness=100 N/m 线性弹簧）、长度沿弹簧方向压缩、安装倾角（tilt_sx/tilt_sy）与安装下探（mount_drop）为引擎模型构建参数（从 `simulator.yaml` 经 mount.py 加载，缺失取内置默认）。静止长度 0.06m（滑块 qpos=0 参考位姿：吸嘴尖 = 安装点 + 轴·L），最大压缩 0.08m（滑块行程限位，超限为带轻微软性过冲的硬限位，不再抛 SpringOverCompressionError）。压缩量/吸嘴尖由引擎读（`PhysicsWorld.get_spring_compression` / `get_pose`）。参数映射见 `spring.py` docstring。
- **工具头驱动（票 04）**：`move_flange` 把法兰位姿写入引擎 mocap 运动学体并逐步沉降弹簧（位移超 5mm 细分子步、每子步 25 个引擎步 = 一个 20Hz 插值间隔），对外签名语义不变、工作半径校验保留。吸嘴尖位姿/压缩量由引擎给出。
- **运动碰撞钳制（票 06，ADR 0019 决策 6）**：`motion_executor.MotionExecutor.move_to`（issue #481 后运动语义所在）20Hz 插值每步写入 move_flange 后调 `SimWorld.check_motion_collision` 判定引擎接触。**预期内接触豁免（正常路径不误伤）**：主动体（吸盘 `toolhead_suction` / 被吸方块刚体）参与、接触法向沿吸盘轴向（点积绝对值 > `MOTION_COLLISION_AXIAL_COS`=0.7）且弹簧压缩量 < max_compression 的接触由弹簧物理吸收——下探被方块顶面顶住、空抓压台面/板面、放置块底触板均不触发截停。**碰撞** = 其余主动体参与的接触（侧向撞击、弹簧压满仍穿透、被吸方块撞板/撞方块等）。碰撞钳制 = 回退到**碰撞前最后无穿透位姿**（上一步插值位姿 = 截停点）并**按到位语义回 OK**——协议零改动、永不回错误码（ADR 0019 决策 5）；超限（穿透深度/法向力超 `simulator.yaml` `collision` 节阈值，`CollisionLimits`）只写 sim 内部日志（双方实体/量值/仿真时间），不进任何协议响应。机械臂连杆不建碰撞体（决策 10）。截停点取舍：单步插值位移 ≤ 5mm（= `MOVE_MAX_POS_STEP`），一步内即钳制，穿透 ≤ 一步推进量。
- **SPRING_OVERTRAVEL 定性（票 06）**：`SpringOverCompressionError → ERROR,SPRING_OVERTRAVEL` 为**协议保留字段，引擎时代不再触发**——旧解析弹簧的过压缩异常已由引擎弹簧滑块行程限位承担（spring.py 退役，ADR 0019 决策 7），弹簧压满纳入碰撞钳制（截停回 OK）而非错误码；异常类与映射保留仅供防御捕获（不新增/不删除协议字段）。
- **泵开关与吸附判定（issue #508，ADR 0018 数据源引擎化）**：GRIP（TCP 与面板同源）= 开泵，RELEASE = 关泵。泵开期间在物理步进收敛点（`SimWorld.step`，后台 ticker 与运动沉降都经过它）**持续判定**——两条件同时满足才吸附：① 引擎接触存在（`physics.contacts()` 中吸盘刚体 `toolhead_suction` 与某方块刚体的接触对）；② 几何包含（吸嘴尖（引擎解算位姿）投影圆（唇边直径 9mm，`SUCTION_TIP_RADIUS`）完全落入该方块顶面（方块局部系判定、含方块 yaw，`_xy_within_square`）；参考点是引擎解算后的吸嘴尖，带倾角时 ≠ 法兰 XY 投影）。候选方块仍限 ON_TABLE；多块命中取距吸嘴尖最近者。判定+吸附收敛在 `_evaluate_suction` 一处（开泵瞬间与持续判定共用同一实现）。**压缩量不再是密封门槛**（min_seal 已退役，压缩量读数保留供展示/渲染）；未吸到返回 None（正常业务结果，不报错）。相机安装偏移仅供视觉取像解算，不参与吸附判定。已持有再开泵、空泵关泵均幂等无异常（GripperBusyError/EmptyGripperError 已删）。
- **吸附 = weld 约束（票 05，ADR 0019 决策 8）**：判定通过后在吸盘弹簧滑块体 ↔ 方块刚体间建 weld（`physics.weld`），被吸方块随动/rz 旋转跟随/参与碰撞全部由引擎约束与动力学承担；旧手工跟随簿记 `_sync_holding`/`_grip_*` 已全删，仓库无第二份「被吸方块跟随」逻辑。weld 参考位姿每次抓取显式计算（anchor + relpose，见 `physics/world.py` weld 取舍），solref 取 `WELD_SOLREF`（实测拖拽跟随 ~1e-6，满足测试 1e-4 容差）。
- **放下**：RELEASE = 关泵（泵态归 False）；持有时 `physics.unweld` 删约束后给足沉降步数（`RELEASE_SETTLE_STEPS`）自由落体落定（引擎是位姿权威），从引擎投影回读落点判定是否落入托盘槽并记录槽颜色与颜色匹配——**允许放错颜色**（color_matched=False），用于暴露 agent 逻辑错误；**不再有人工落点微扰**（旧 ±0.0005m/±0.5° 已退役，引擎沉降引入真实差异，取舍理由见 devlog 票 05）。关泵后吸盘与方块之间只剩普通刚体接触（弹簧压缩力与摩擦由引擎结算）。
- **工作半径**：move_flange 校验目标位姿到基座原点距离 ≤ 0.8865m（AUBO-i5，常量 `AUBO_I5_WORK_RADIUS_M` 单一实现于 `robot_protocol.limits`，与 Agent 侧扫点可达性预检共用，issue #632），越界抛 WorkRadiusExceededError；运动时长模拟在 `motion_executor.py`（插值步进写 move_flange），world 层保持瞬时设置。
- **锁定**：Workbench.locked 默认 True，防面板误拖；randomize_layout 属整体重摆，不受锁定限制。
- **种子**：randomize_layout(seed) 用独立 random.Random(seed)，不污染全局、不消费世界微扰流；同种子完全复现，不传种子真随机。方块先做 XY 拒绝采样（中心距 ≥ 0.04 不重叠）再整体镜像到引擎沉降 RANDOMIZE_SETTLE_STEPS 步到 3D 静止，空间不足抛 SimulatorError。
- **snapshot()**：可 JSON 序列化 dict（供面板状态推送与测试断言）；**对外字段一字不改（web 面板协议红线，ADR 0019）**——方块对外 x/y/yaw 由引擎 3D 位姿投影得出，不新增 z/翻倒等字段（内部信息如需展示走 sim 自有面板内部通道）；TaskCard 字节图片不内嵌，只给引用说明。结构回归由 test_world_model 的 schema 对比测试守护。
- **面板视图（panel_view，issue #482）**：sim 自有面板内部通道（ADR 0019 预留「内部信息走 sim 自有面板内部通道」）——`SimWorld.panel_view()` 产出 `GET /api/panel/view` 载荷：方块/托盘板基系 3D 位姿（含真实 z 与翻倒四元数，从引擎读，与 renderer 同一路径）+ 局部系 x/y/yaw + 几何尺寸表（单一事实源 = 实体/模块常量）；与对外 snapshot() 并行，对外字段一字不改的红线不变。Web 面板前端纯渲染 + 事件回传：渲染消费视图 pose3d/geometry（不再自建平行世界模型），拖拽提交仍用局部系 x/y/yaw（POST 载荷不变）；裁判 POST 返回体统一切为视图载荷（唯一消费者是本前端，属内部通道）。
- **面板机械臂控制与场景锁（issue #457）**：面板机械臂端点（`POST /api/arm/jog` / `POST /api/arm/goto`）经 `MotionExecutor`（runner 注入，与 TCP 通道同一实例）——点动相对当前法兰走一步：平移 = 当前位姿 + dir·step（step 为毫米）、旋转 = ROTATE_REL 同口径（RPY 增量 Z-Y-X 序叠加当前姿态，`rpy_to_quaternion`，step 为度）；直达 XYZ 米 + RX/RY/RZ 度固定 FAST 挡；运动中再发命令经执行器串行锁排队（与 TCP 同语义）。**场景锁定键**：会话态内存锁（web 层，重启回默认不锁；`POST/GET /api/scene/lock`），锁定后拖拽类端点（blocks/tray/cards/workbench move）返 409，机械臂端点不受限（锁场景不锁臂）；与 `workbench.locked` 两级叠加（场景锁 = 总闸，workbench.locked 语义不变默认 True 只锁工作台）；锁是 web 层会话态，**不放 world**——由 app 层附加到面板视图载荷（`scene_locked` 字段，`SimWorld.panel_view()` 保持纯 world 层）。
- **重物化（rematerialize，issue #485）**：`SimWorld.rematerialize(mount=None, *, settle_steps=...)`——带着现有世界状态整体重建引擎场景，工具头安装参数（编译期烘焙进 slide 关节）运行时调节的唯一通道。流程：重建前从引擎逐刚体读全 3D 位姿（方块含翻倒姿态——`block_pose` 公开读数、托盘板、法兰 mocap、吸盘弹簧压缩量）→ 持有中方块先解焊 → 应用新安装参数（mount=None 保留当前参数，即同参重建）→ `physics.clear_scene()` 清空后以新参数重建（复用 `_build_physics_scene` 可重入性；新参数→新 SuctionSpring→ToolHead.spring）→ 写回全部刚体 3D 位姿（**不从实体缓存重镜像**——缓存只有 x/y/yaw/z 投影，翻倒姿态会丢）与压缩量 → 持有中方块按当前相对位姿重焊（`physics.weld` 本就逐次重算参考位姿）→ 沉降。语义保证：调参不得改变除工具头几何外的世界状态；**前提：无在途运动**——运动执行器插值循环正在写引擎，重建会抽掉其脚下状态；运动中拒调是 #469 面板调参端点的 409 职责（`MotionExecutor.busy` 只读属性 = 运动锁占用中，只增不改）。**面板通道（issue #469）**：面板「工具头安装参数」滑块/数值输入调运行态（相机直写 + 吸盘 rematerialize，即时生效不自动落盘），「保存到 simulator.yaml」经 `save_toolhead_mount` 写回、「重置为文件值」经 reload 端点重读重物化。裁判 reset 复用此路径（`reset_to_default`，从 fresh `default_world()` 状态重物化，世界对象身份不变，安装参数一并还原；settle_steps=0 恢复与 `default_world()` 构造态逐位一致）。
- **渲染器语义**：方块/槽色用对准 `vision/opencv/detector.py` DEFAULT_THRESHOLDS 色域中段的纯色（台面/背景为 S=0 灰防误检）；方块从引擎读真实 3D 位姿（直立/落槽板面/翻倒/被吸起随法兰走一律正确，落槽 z=0 粗糙点已消解）；渲染不改变世界状态。**WebGL 渲染（issue #752）**：`WebGLRenderer`（render/webgl/）经 headless Edge 向出图页要图（CAPTURE 后端经 render/selection.py 启动期选择，缺省 webgl——#926 双闸对拍裁决：OptiX 契约/红线过、人工闸因任务卡纹理缺陷 #947 不过，缺省保持 webgl、OptiX 显式 opt-in；OptiX 后端见 render/optix/，#925），场景模块 web/static/scene/ 面板与出图共用；六色 RGB 单一颜色源在 scene/entities.js；确定性「同种子逐字节一致」断言已退役，改语义断言（形状/dtype、世界不变、六色色域命中，见 tests/simulator/render/webgl/）。**路径追踪出图引擎（拟真渲染，2026-08-24）**：CAPTURE 渲染器默认 `engine="pathtrace"`（simulator.yaml `render` 节配置，three-gpu-pathtracer 面积光连续软阴影 + IBL 环境 + 蒙特卡洛累积 + glslSmartDeNoise 降噪），面板预览恒光栅；设计思想/调参方法论/实测性能/踩坑记录见 `docs/design/12-simulator-realistic-rendering.md` §8。
- **彩色面（issue #503）**：方块颜色绑定**局部 +Z 物理面**（出厂顶面），不跟随世界朝向——方块被碰翻后彩色面随体转向、朝上的面呈白/浅灰哑光（`BLOCK_SIDE_COLOR`，#742/#752 PR-3 按真机白化，S=0 不入检测色域），视觉检测不到翻倒方块（"翻了 = 失误"在仿真里成立）；托盘色槽/任务卡/工作台渲染不受影响；3D 观察窗方块按「组形态（白坯本体 + 局部 +Z 彩色贴纸面片）」构建，由前端与出图页共用 scene/ 模块同步（issue #503 彩色面语义不变）。
- **隐形围栏（issue #503）**：工作台边缘恒启用的不可见物理墙（四堵 mocap 运动学体，半边长 `TABLE_HALF_EXTENT` 随工作台 yaw 旋转），对方块与托盘板生效（`add_box` conaffinity=3 与墙 `WALL_COLLISION` 位 1 互通）、工具头经 contype 隔离不受影响；墙体无开关、尺寸不可调；撞墙软接触（`WALL_SOLREF`）不反弹飞出感；不可见是天然的（软渲染器与 three.js 都不渲染物理 geom），`panel_view` 不新增墙的表达。
- **拖拽钳制（issue #503）**：方块/托盘/任务卡的拖拽落点（工作台局部系）一律钳到围栏内缩对象半尺寸的矩形（`clamp_point_to_fence` 纯函数，尺寸单一数据源 = 实体/既有常量）；工作台自身拖拽不钳制；前端复用同一语义做即时反馈（服务端为权威）。
- **姿态人工干预（issue #503）**：扶正（`right_block`/`right_all_blocks`）保持方块 XY 与中心 z、姿态写回直立（彩色面朝上、yaw 归零），30mm 立方体翻倒/直立中心同高故 z 不变；yaw 步进（`rotate_yaw`）绕世界 Z 轴 ±5°/±45° 两档，对象 = 方块（free 刚体旋转后沉降）/ 托盘整板（刚性旋转/移动板体，板上接触方块钢体随动——摩擦力简化等效，issue #549；翻倒方块保持翻倒姿态、持有中不随动）/ 任务卡（非物理实体，直接改 yaw 字段）；两者均受「锁定场景」约束（web 端点拦截），持有中拒绝（明确报错，不隔空拧动吸着的东西）；步进旋转的过程动画（issue #553/#561）由 web 层 YawAnimator 经 `apply_yaw_delta` 分步推进，中间帧即真实世界状态，终态与原子一步到位逐字段一致。
- **视觉链路（票 07 核对定稿）**：CAPTURE 出图与检测输入源 = 引擎 3D 位姿——方块在板面上高 6mm（块底 = Plate.thickness）、翻倒姿态真实，均由引擎位姿投影满足，`_TRAY_FLOOR_Z`/`_PLACE_ANCHOR_Z` 等标定层高度约定与引擎几何一致（标定层 ground truth 语义不变，e2e 装配闭环以此验收）；相机六参数（`camera_dx/dy/dz/rx/ry/rz`，mount.py/simulator.yaml；rz 为 issue #533 新增安装转角）语义不变——引擎化后工具头位姿含倾角，相机位姿随之正确；针孔投影数学单一来源在 `camera.py`（渲染/标定均经 VirtualCamera，只换位姿输入不抄第二份公式），已含镜头畸变（issue #504/#795：渲染侧经 GLSL 后处理与 project_camera 同一数学模型逐像素应用（scene/distortion.js），webgl 语义测试对拍；非零畸变下平面单应拟合有固有残差，默认 0 无影响）；视觉对外检测输出协议不变（协议零改动红线）；方块翻倒后视觉检测不到属合理行为（真实相机同样拍不到），不为翻倒方块新增检测逻辑。

## 测试

测试在 `tests/simulator/`（tests/ 单树三块之一，issue #528 并入；pyproject testpaths
已含，全量 `uv run pytest tests/`，单块快跑用显式路径）：

```bash
uv run pytest tests/simulator/ -v
```

**Web 面板前端纯逻辑（node）**：`tests/simulator/panel_js/` 用 node 内置 test runner
覆盖 `web/static/panel_logic.js` 的拖拽纯逻辑（issue #487：抓取偏移/#443 z 保持/
submitLocal/冻结 epoch；pytest 不收集 .mjs，与上方命令互不干扰）。issue #457 后
机械臂控制与场景锁纯逻辑（步长选择/点动直达载荷/拖拽允许判定 canDrag）同归
panel_logic.js，由 `panel_arm.test.mjs` 单测覆盖；issue #469 后工具头安装参数
调参纯逻辑（参数分组/载荷组装/回显铺平）由 `panel_mount.test.mjs` 单测覆盖；
issue #549 后托盘拖拽骑板随动预览纯逻辑（`trayRiderOffsets`：骑板三条件判定
（非 gripped + 板矩形内 + 底面贴板面容差）+ 相对托盘中心向量偏移，供拖拽预览
实时平移跟随）由 `panel_logic.test.mjs` 单测覆盖。
issue #752 后 `scene/` 相机矩阵纯逻辑（`scene/camera_math.js`：投影矩阵由
fx/fy/cx/cy/近远面组装、NDC↔像素换算）由 `scene_math.test.mjs` 单测覆盖（node
直接 import，不依赖 three/DOM）。
issue #795 后环境光档纯逻辑（原 #752 PR-2 光影模式拆分；预设下拉选项映射
`lightingOptions`——选项集合
由调用方从 `scene/lights.js` LIGHTING_PRESETS 键传入（唯一数据源，app.js 传
Object.keys）、label 文案 `LIGHTING_LABELS` 覆盖/缺省回落键名，面板不硬编码第二份
清单；切换请求载荷 `lightingRequest`）由 `lighting.test.mjs` 单测覆盖。
issue #752 PR-3 后表面材质纯逻辑（`scene/materials.js`——刻意不 import three、
THREE 经依赖注入保持 node 可直接 import：档案校验 `parseProfile`（缺键/有界参数
越界/baseColor 非 0xRRGGBB 抛错）、工厂参数映射 `materialFromProfile`、surface
白名单 `SURFACES`/`surfaceMesh`、`fetchProfile` 静态路由 fetch+缓存（404/坏档案
抛错）、`applyMaterials` 换材质保留阴影/拖拽语义；panel_logic.js 材质部分——
下拉选项映射 `materialOptions`（label 缺省回落档案名）与激活载荷 `materialRequest`）
由 `materials.test.mjs` 单测覆盖。
issue #795 后镜头畸变调参纯逻辑（`DISTORTION_PARAMS` 五系数定义表（键/标签/逐参数
注释）/ 请求载荷 `distortionRequest`（五系数全量 POST 契约）/ 回显铺平
`flattenDistortionResponse`（GET 响应 → 平铺值，null 透传判定））由
`distortion.test.mjs` 单测覆盖。
issue #795 后 `scene/lights.js` 双光源正交性（环境档切换不动腕部层、腕部开关不动
环境层、出图页腕部光初始默认关、腕部光挂相机盒、未知环境档抛错）与 #948 PT
灯纹理显式 `renderOrder` 优先于随机 UUID 的稳定排序由
`lights.test.mjs` 单测覆盖——lights.js 静态 import three（vendor，gitignore），
本测试动态 import vendor three，vendor 缺失时整体 skip（登记见 tests/AGENTS.md）。
拟真渲染后 `scene/textures/` 程序纹理纯逻辑（prng.js 确定性/值域 + tray_print.js
`trayRingLayout` 版式——与 scene/index.js applyView 槽色块摆位同一变换，错位即渲染
错位）由 `textures.test.mjs` 单测覆盖。
运行方式见 `web/README.md`「前端纯逻辑测试」；真浏览器验证由用户手动执行
（清单见 issue #487）。

**面板机械臂控制/场景锁端点（pytest）**：`tests/simulator/test_panel_arm.py` 直测
`create_panel_app(world, renderer, executor=executor)`——点动走一步位姿变化（平移
mm/旋转 °）、直达 FAST 挡到位、参数校验 400、未注入执行器 503、场景锁 409（拖拽
类端点）与锁中臂可动、锁状态可读（视图载荷 + 独立端点）、锁是会话态内存。
**面板工具头安装参数调参端点（pytest）**：`tests/simulator/test_panel_mount.py`
直测调参（相机直写 / 吸盘 rematerialize 后吸嘴尖位移）、save 写回保留注释与未知节
（文件路径 monkeypatch 到 tmp_path，绝不碰仓库根 simulator.yaml）、reload 重置、
MotionExecutor.busy 运动中 409、非法吸盘倾角 422。
**面板环境光档端点（pytest，#795 双光源模型；原 #752 PR-2 光影模式拆分）**：`tests/simulator/test_panel_lighting.py`
直测 GET/POST `/api/render/lighting`（注入 `render_testkit.LightingRecordingRenderer`
替身——记录环境档切换、渲染仍走 FakeJpegRenderer）——GET 返回当前环境档（来自渲染
器实例属性）、POST 对 CAPTURE 与面板预览两个渲染器同步 set_lighting、非法 body
（缺字段/非字符串 422、空串 400）、未知非空预设 id 放行（Python 不校验清单）、
视图载荷附加 lighting 字段并随切换更新（#457 scene_locked 先例）；**正交性（#795）**：
POST 切环境档绝不动腕部光层（wrist_light 保持），视图载荷另附 `wrist_light` 字段
（随渲染器 set_wrist_light 更新，DO_00 协议为源）。
**面板表面材质端点（pytest，#752 PR-3）**：`tests/simulator/test_panel_materials.py`
直测 GET `/api/materials` + POST `/api/materials/activate`（注入
`render_testkit.MaterialsRecordingRenderer` 替身）——GET 清单（available 按档案
surface 字段归组（桌面 3 档/托盘 1 档、跨组不混入）、active 来自渲染器实例属性、
档案目录缺失 create_panel_app 抛 SimulatorError）、静态路由 `/materials/<名>.json`
可达（schema 含 surface 字段）、POST 对两个渲染器同步 set_materials（tray_board
同机制）、缺字段/非字符串/未知 surface/档案不属于该 surface（含跨组）一律 422、
视图载荷附加 materials 字段并随切换更新；
`load_materials` 单测（缺省默认/部分回落/未知 surface/类型错/空串/非映射/未知
档案名放行——镜像 lighting 口径）在 `test_mount_config.py`。
**面板镜头畸变调参端点（pytest，#795）**：`tests/simulator/test_panel_distortion.py`
直测 GET/POST `/api/camera/distortion` + save + reload（注入
`render_testkit.DistortionRecordingRenderer` 替身）——GET 回显五系数（无畸变能力
渲染器各键 null）、POST 对 CAPTURE 与面板预览两个渲染器同步 set_distortion（缺字段/
非数值 422）、save 写回 simulator.yaml（save_camera_distortion，ruamel round-trip）、
reload 从文件重读重置运行态（无畸变能力渲染器 save 409）。
**姿态人工干预/隐形围栏（pytest，issue #503）**：`tests/simulator/test_world_ops.py`
直测 SimWorld——方块/托盘板被推向工作台边缘被隐形围栏拦下不出界（含工作台旋转后
围栏跟随）、扶正（`right_block`/`right_all_blocks`：侧躺方块直立且 XY 不变、持有中
拒绝）、yaw 步进（方块 ±5/±45、托盘整板、任务卡 yaw 字段）、拖拽钳制纯函数
（界内不动/界外钳到边）；**面板吸盘/扶正/步进端点（pytest）**：`tests/simulator/
test_panel_ux.py` 直测——grip/release 端点与 TCP 同一底层实现（泵开关模型：返回
{ok, holding, pump_on}，ok 恒 True；panel_view 含 pump_on 且随开关翻转、对外
snapshot 不含 pump_on）、right/rotate_yaw 端点（场景锁与持有中 ok:false + reason）、
拖拽端点落点钳制；
**渲染投影数学与命名（pytest，issue #504/#752）**：`tests/simulator/test_renderer.py`
（改名语义）保留 `render/camera.py` 投影数学单测（cv2.projectPoints 独立 oracle 对拍/
畸变方向手算/安装偏移/倾斜/rz 转角）与 `capture_filename` 真机命名；PinholeRenderer
专属测试（确定性/面片裁剪/深度缓冲/着色/噪声/任务卡贴图/逐字节一致）已随 WebGL
渲染统一删除（issue #752），迁移为 `tests/simulator/render/webgl/` 的语义测试。
**WebGL 渲染语义（pytest，issue #752）**：`tests/simulator/render/webgl/`
`test_webgl_renderer.py`（真实 headless Edge 出图，`webgl_available()` skipif——无
playwright/系统 Edge/GPU 环境跳过，登记见 tests/AGENTS.md）——render 形状/dtype
（3072×2048×3 uint8）、渲染不改变世界状态（panel_view 语义相等）、六色块顶面色域
命中（HSV 落 DEFAULT_THRESHOLDS，锁"好识别默认场景"）、面板预览 768×512、
**双光源两层亮度语义（#795 双光源模型）**：`ambient_only` 出图平均亮度显著低于
`default`（真实出图比例断言，保守阈值，锁"环境档确实变暗"）+ 残余环境光下腕部光
开/关出图亮度显著差异（同时锁正交性——切腕部光不动环境档）、**畸变对拍（#795）**：
`set_distortion` 后出图与 `VirtualCamera(distortion=...).project_camera` 逐像素对拍
（GLSL 与 project_camera 同一数学模型，锁定不漂移）、**表面材质激活链路（#752 PR-3）**：
`set_materials` 切换后出图成功（形状/dtype 不变）且世界状态不变
（出图页经 /materials/ 静态路由 fetch 档案换材质；不断言观感——观感由主会话
人眼把关，#743）；
`test_pathtrace_renderer.py`（拟真渲染，skipif 同守卫）——**PT 语义五连**：形状/dtype、
世界状态不变、六色块顶面色域命中（3×3 中位滤波抑制低采样噪点）、`ambient_only` 显著
暗于 default、腕部光开/关亮度显著不同（#795 双光源语义在路径追踪引擎的镜像锁定）；
**低采样口径（pt_samples=4）**——语义断言不吃采样数（噪点由生产默认 16 采样 + 降噪
承担，观感由主会话人眼把关）；
**渲染后端选择与探测（pytest，#925/ADR 0025）**：`tests/simulator/render/test_selection.py` 表驱动覆盖选择矩阵（严格 optix/webgl 不降级、auto 三档 only-unavailable 降级、engine=raster 不探 pathtrace、probe 可用后构造/prepare 失败原样抛且 close 半初始化 adapter、默认 webgl 探测绑定 page_url（回归：曾漏传致生产 webgl 路径启动即 TypeError→runner 静默死亡→pytest-timeout 线程法转储触发原生 AV→xdist worker 崩溃拖死全组））——全部注入 probes/factories 替身，无浏览器/GPU/wheel 依赖；`render/optix/test_optix_available.py` 探测分类（fake wheel 模块注入，CI 安全）；`render/optix/test_optix_params.py`（快照→desc 语义：网格基元/材质目录/实例清单 25/相机 tan 半角/主光面积光 emission=6.5 P0 标定/环境 0.39/腕部标定/六色表与 entities.js COLOR_RGB 锁同源）与 `test_optix_renderer.py`（fake `_native` 只伪造 GPU 边界：档位尺寸、prepare 转换+预热、render kwargs 映射、材质变化自动重 prepare、光照不重建、close 幂等）需 optix extra（find_spec 守卫整体跳过，登记见 tests/AGENTS.md）；`render/webgl/test_webgl_available.py` 真浏览器探测（webgl_gpu 串行组：硬件 raster/pathtrace、SwiftShader raster 可用、**SwiftShader 对 pathtrace 物理排除**（pathtrace_unsupported + 软件渲染器 reason）、raster 硬件 WebGL2 失败→SwiftShader 末档救回）；test_sim_cli 增补 runner 生命周期（#925 重排）：面板先起（选择的 page_url 回调可用）→预览 prepare→选择→on_started 严格次序、backend=optix 显式接线（真实 selection+注入 probes/factories，optix 工厂收到 render.optix.profile）、选择失败逆序清理（预览 close/端口释放）；旧「PR-A 期非 webgl 启动即报错」测试随行为退役删除。

**共享渲染契约与 OptiX GPU 闸（pytest，#926 双闸对拍）**：`tests/simulator/render/contract.py` 是 WebGL/OptiX 单点业务契约（非收集文件）——六节断言只走公开接口（CaptureService.render/RenderState.set_*/world.toolhead.light_on），色检测用生产 ColorDetector.detect_all（六色各恰 1 = 橙黄不串色 + 检出中心对齐 VirtualCamera 投影落点）、投影 oracle 用公开 project/project_camera、无副作用锁 world.panel_view()+渲染运行态、双光源正交（ambient_only×0.5 / 腕部光×1.5 且不动环境档）、材质档只影响对应 surface（table→white_paper 亮度变化 + 六色不受影响）、畸变方向对拍（k1=-0.5 桶形：畸变预测像素命中、针孔落点挪空；在世界初始拍照位执行——契约摆位方块离光轴太近、位移与方块半宽同量级无法区分直通）。摆位 fixture `make_contract_rig()`：六方块条带正上方悬停（法兰预偏 −CAMERA_DX_DEFAULT，托盘槽排除画面外）。消费三处：render/webgl/test_webgl_renderer.py（raster）、test_pathtrace_renderer.py（8 采样低噪版）收敛为「契约 + WebGL 专属预览测试」（旧六节重复断言删除）；render/optix/test_optix_gpu.py（`optix_available()` skipif + `pytest.mark.optix_gpu` + xdist_group("render_gpu")，与 WebGL GPU 用例同组串行防两 adapter 抢卡）跑契约（quality 档）与三档性能矩阵（performance/balanced/quality 各预热 3 + 正式 30 帧，Python render() 入口 mean/P95 ≤200ms 红线，帧间微移 ±1mm 触发逐帧 IAS 更新；分段细化归 tools/optix_probe/benchmark.py）。本机实测：三后端契约全绿；红线 performance 49.7/53.9ms、balanced 61.6/67.8ms、quality 86.2/97.2ms、reference 177.6/199.0ms（只记录）全过；人工拟真闸任务卡内容缺失（功能级）不过 → 缺省保持 webgl（#947），证据 tools/optix_probe/results_pr_d/。
**#947 已拍板目标（尚未实现）**：施工顺序 #960→#955→#961；任务卡规范像素进入不可变快照、OptiX 真实 UV/CUDA texture、原 `reference` 改名 `full_resolution`，性能闸目标 mean ≤200ms/P95 ≤220ms，真实任务一三连读卡后才切缺省 `auto`。函数级指南以三个子票正文为准。
`test_protocol.py`（纯 Python 无 skipif）锁 view_matrix 组装数学 + CapturePayload
序列化契约（含 lighting/wrist_light/materials/distortion 字段直传 JS）+ 畸变接受与
set_distortion 切换（非 5 元素抛 SimulatorError）；`test_vision_webgl.py`（skipif）——
CAPTURE 按位姿出图/HSV 检测/全链路解算基坐标（vision_server 既有链路回归）；
`test_mount_config.py` 的 run_sim 面板帧预览分辨率接线保留（skipif，验证真 WebGL
预览渲染器接线）与 `load_lighting_preset` 单测（环境光档 #795：缺省/合法/非法非字符串/空串/未知键
/非映射/未知非空 id 放行）、`load_materials` 单测（#752 PR-3，见上文）、`load_render_config` 单测（拟真渲染 render 节：缺省默认/读取/非法引擎/非法采样数/未知键）与
`save_camera_distortion` 三节（写回 camera 节五键、ruamel round-trip 保留注释与
未知节、与 save_toolhead_mount 各管各的键）。
面板/视觉 TCP 协议测试（test_panel_app/test_vision_server 等）与 runner 集成测试
（test_sim_cli 三件套起停清理/布局恢复，经 run_sim 的 capture_renderer/panel_renderer
注入缝）注入 `tests/simulator/render_testkit.py` 的 FakeJpegRenderer（只伪造浏览器
I/O，CI 无浏览器可跑）；test_sim_cli 另有 **runner 环境光档接线断言（#795 双光源模型）**——
monkeypatch WebGLRenderer 为记录构造参数的替身 + load_lighting_preset 返回特定值，
断言 CAPTURE 与面板预览两个渲染器构造都收到同一环境档启动初值（lighting）且腕部光
初值 = `world.toolhead.light_on`（wrist_light，默认 True），面板
`/api/render/lighting` 能对两个渲染器同步切换环境档（capture_renderer 注入链路）；
**runner DO_00 腕部光联动断言（#795；原 #763 整档联动演进）**——旧启动一次性对齐
纯函数 `align_lighting_with_light_on` 已退役删除（不再存在矛盾态：环境档 = yaml
原样、腕部光 = light_on）+ 默认世界灯开断言 + 经真实 TCP LIGHT_OFF/LIGHT_ON 对
两个渲染器同步切腕部光层 set_wrist_light（环境档不受影响，正交性断言）；
**runner 材质接线断言（#752 PR-3）**同模式（load_materials 启动初值 + GET 清单/
静态路由/POST activate 同步切换/未知 surface 与未知档案 422）；
**runner 出图引擎接线断言（拟真渲染）**同模式（monkeypatch load_render_config 返回
RenderConfig(engine="pathtrace", pt_samples=8)，断言 CAPTURE 渲染器构造收到
engine=pathtrace + 采样数、面板预览恒 engine="raster"；替身渲染器兼容
engine/pt_samples 构造参数）。
`test_panel_lighting.py` 另锁**正交性与反向不打通（#795）**：POST 切环境光档绝不动
腕部光层（wrist_light 保持，唯一源 = DO_00 协议），环境档切换不回写
`world.toolhead.light_on`。
**布局存档（pytest，issue #507）**：`tests/simulator/test_layout_store.py` 直测
LayoutStore（tmp_path 注入 root）——save → 全新世界 apply 逐字段一致（工作台/托盘/
卡片位姿、方块基系 3D 位姿含翻倒四元数、图片字节无损 round-trip、last 指针）、同名
覆盖、命名过滤、持有中拒绝、损坏存档（截断 YAML/缺图片/未知键/颜色非法/bool 数值）
报错带路径 + 列表容错、delete 清指针；`tests/simulator/test_panel_layouts.py` 直测
面板四端点（TestClient + tmp_path store 注入）——列表/save/load 端到端、持有中
ok:false、未知名 404、场景锁/运动中 409；`tests/simulator/test_sim_cli.py` 增补
启动恢复——预置 last 指针 + 存档 → run_sim 起来后 snapshot 为存档布局；空目录无
指针 → 默认布局（不随机）。

**旋转步进动画（pytest，issue #553/#561）**：`tests/simulator/test_yaw_animator.py` 直测
YawAnimator——分步终态与原子 rotate_yaw 逐字段等价、节奏（90°/s 与 0.15s 下限实测墙钟）、
动画中世界可读且每个采样点骑板随动不变量成立（中间帧即真实状态）、打断续转（stop 后从当前
yaw 续转 / 并发 rotate 打断在途）、stop_and_wait 让位场景写入、校验失败零触碰、持有骑板
全程不随动；面板端点「返回即到位 + interrupted 字段」由 `test_panel_ux.py` 增补。

```bash
node --test "tests/simulator/panel_js/*.test.mjs"
```
