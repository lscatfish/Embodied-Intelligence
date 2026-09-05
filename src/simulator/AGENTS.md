# simulator/ — 仿真世界模型、渲染后端、仿真 TCP 服务与一键启动

全量仿真的领域子包：`world/` 纯 Python 无 I/O 世界数据模型、`physics/` mujoco 3D 物理引擎封装、`render/` 渲染后端（WebGL / OptiX sidecar wheel）、`motion/` 运动执行器、`net/` 仿真 TCP 服务端、`store/` 布局存档、`config/` 配置加载、`web/` Web 面板；顶层 `runner` 把共享同一 SimWorld 的三件套（机械臂 TCP + 视觉 TCP + Web 面板）一键拉起，`cli` 是独立启动入口 `embodied-sim`。

## 文件地图

- `README.md` — 使用说明（快速启动 / CLI 参数 / 面板操作 / 测试 / 与冒烟服务区别）
- `__init__.py` — 纯 docstring 包声明，符号一律经定义模块全路径导入（无门面 re-export）
- `cli.py` — 启动入口 `embodied-sim`（`simulator.cli:main`，注册于 pyproject `[project.scripts]`）：参数 `--host/--robot-port/--vision-port/--panel-port/--seed/--image-dir/--time-scale/--capture-fail`；日志初始化用 stdlib logging，不依赖 `embodied_agent.logging_utils`
- `runner.py` — `run_sim(...)` 三件套编排：构造同一 SimWorld（`default_world(seed)`，渲染噪声同种子）与同一 `MotionExecutor`（同时注入 robot_server 与 panel_app，面板与 TCP 共用运动语义/串行锁）；单一 `RenderState`（lighting/materials/render 节为唯一运行态）+ CAPTURE（全分辨率）/面板预览（`PANEL_PREVIEW_WIDTH/HEIGHT`=768×512，恒 raster）两个 `CaptureService` 共享同一状态；CAPTURE adapter 缺省经 `select_capture_renderer` 启动期选择（backend=webgl 严格 / optix 显式 / auto 分级降级，缺省 auto），选择结果与 capture 服务经 provider 回调晚绑给 `OptixProfileService`；启动顺序：面板静态服务 → 面板预览 prepare → CAPTURE 选择（probe→构造→prepare，失败原样抛出不降级）→ vision server → robot/vision TCP → 物理 ticker → `on_started(SimEndpoints)`（port=0 透出系统分配真值）；`layout_root`（缺省 `data/sim_layouts/`）启动恢复 last 布局，指针缺失/存档损坏告警后回默认布局；`capture_renderer`/`panel_renderer` 可选参数为测试注入缝（替身经 testkit `make_capture_service` 包装）；一次一采图失败注入控制器（#1403）经工厂晚绑定注入面板（panel app 构造早于 vision server 创建）；Ctrl+C/面板退出/任务取消走同一条 finally 清理链，按已创建资源逆序清理；LIGHT_ON/OFF 唯一写 `world.toolhead.light_on`，环境档初值 = `lighting.active`，切环境档不回写 light_on
- `config/mount.py` — `simulator.yaml` 唯一加载入口（顶层节白名单 camera/suction/collision/lighting/materials/render）：`ToolheadMount`（ADR 0018）+ `CollisionLimits` + `load_sim_config`/`load_toolhead_mount`/`load_camera_distortion`/`load_collision_limits` + `load_lighting_config`（active/presets/wrist/shadow/pathtrace → LightingConfig，预设表/腕部光/阴影/PT 换算系数唯一真相源，未知档启动即抛）+ `load_materials`（{surface: 档案名}，`MATERIAL_SURFACES=("table","tray_board")`，节缺失取内置默认 `painted_steel`/`tray_default`）+ `load_render_config`（backend ∈ auto/optix/webgl、`WebGLRenderConfig(engine, pt_samples)`、`OPTIX_PROFILES=("performance","balanced","quality","full_resolution")`，缺省 auto/pathtrace/16spp/full_resolution）；写回 `save_toolhead_mount`（camera/suction 十键）+ `save_camera_distortion`（畸变五键）+ `save_render_optix_profile`（render.optix.profile，先过白名单），ruamel round-trip；缺失取内置默认，未知键/非法值抛 SimulatorError
- `config/settings.py` — `ROBOT_PORT_DEFAULT=8888` / `VISION_PORT_DEFAULT=8000` / `IMAGE_DIR_DEFAULT="./data/images"`；`SimSettings` 从 `.env` 实时加载 `ROBOT_PORT`/`VISION_PORT`/`IMAGE_DIR`（优先级：CLI 显式参数 > .env > 内置默认）
- `world/entities.py` — dataclass 实体（实体 = 引擎刚体的视图，ADR 0019）：`Block`（六色 30mm）、`Plate`（托盘板，尺寸单一数据源 `PLATE_HALF_X/HALF_Y/THICKNESS` = 297×210×6mm）、`Tray`（2×3 六槽，持有 Plate）、`TaskCard`（`CARD_HALF_X/Y`、`CARD_Z`）、`Workbench`（`locked` 默认 True）、`ToolHead`（法兰 + 相机六参数安装偏移 + `SuctionSpring` + `light_on` 默认开 + `pump_on`）、`LayoutData` 纯数据
- `world/spring.py` — 吸盘弹簧参数 + 安装几何（ADR 0018 值类型）：`SUCTION_REST_LENGTH=0.06`、`SUCTION_MAX_COMPRESSION=0.08`、唇边直径 9mm（`SUCTION_TIP_RADIUS`）、`SUCTION_SPRING_STIFFNESS=100`；参数 → 引擎弹簧滑块映射写在本模块 docstring；压缩量读数保留供展示，不是吸附门槛
- `world/errors.py` — `SimulatorError` 基类 + `SpringOverCompressionError`（协议保留字段对应异常，引擎时代不触发）+ `WorkRadiusExceededError`
- `world/world.py` — `SimWorld` 聚合根：持有 PhysicsWorld + 坐标换算（委托 `coords.py`）+ `move_flange`（驱动法兰 mocap + 弹簧沉降）+ `grip`/`release`（泵开关模型，判定+吸附收敛 `_evaluate_suction` 一处）+ `check_motion_collision` + 种子化 `randomize_layout`（引擎内 3D 不重叠沉降）+ `rematerialize`（工具头安装参数运行时重建引擎场景）+ `current_mount`（运行态安装参数 → ToolheadMount 唯一映射，#1165）+ `apply_layout`（吃 LayoutData 纯数据）+ `snapshot`/`panel_view`/`render_snapshot`（同一把 `_state_lock` 内组装冻结值）+ `set_card_image`/`card_image`（任务卡原始字节唯一读写口）+ `right_block`/`right_all_blocks` 扶正 + `rotate_yaw`（±5/±45° `YAW_STEP_STOPS`；`validate_yaw_rotation`/`apply_yaw_delta`/`settle_yaw_rotation` 分步原语）+ `set_tray_pose`（骑板方块随动）+ `clamp_point_to_fence` + `TABLE_HALF_EXTENT=0.6` 单一来源
- `world/coords.py` — 纯 yaw 平面刚体变换纯函数（table_to_base / base_to_table / table_yaw_to_base / base_yaw_to_table / table_upright_quaternion / xy_within_square），2D yaw 变换全仓唯一实现：SimWorld 坐标换算、Tray 槽位几何（slot_center/slot_at）与板面判定（`_points_on_plate`/`_rest_z_for_block` 角点）全部委托本模块（#1090）
- `world/layout.py` — 默认布局工厂 `default_world()`
- `physics/world.py` — `PhysicsWorld` mujoco 封装：`add_plane`/`add_box`（可选 contype/conaffinity 碰撞组）/`add_mocap`/`set_mocap`/`add_spring_slider`/`get_spring_compression`/`set_spring_compression`/`weld`/`unweld`/`contacts`/`add_wall`/`clear_scene`/`step`；常量 `WELD_SOLREF`、`DEFAULT_SOLREF=(0.005,1)`、`WALL_COLLISION=2`（隐形围栏位 1）、`WALL_SOLREF`；mujoco 原生对象（MjSpec/MjModel/MjData）不进包外签名与返回值，对外只暴露 RobotPose/ContactReport；内部一把 threading.Lock 串行化步进与读写
- `physics/ticker.py` — `PhysicsTicker` 常驻后台固定 Hz 步进薄驱动（默认不启动，runner 启动时 start），accumulator 对齐墙钟
- `render/camera.py` — `VirtualCamera`：内参 3072×2048（对齐真机 VM 出图）、HFOV 60°、畸变五系数 k1/k2/p1/p2/k3（OpenCV 惯例，默认全 0）、法兰安装外参（ADR 0018 六参数，rz 为绕安装轴转角）；`project_camera`/`project`/`to_camera` 投影数学单一来源；`frame_from_world_snapshot` 生成一帧相机参数
- `render/renderer.py` — `SceneRenderer` 抽象（`prepare`/`render`/`render_jpeg`/`close` 幂等）+ `capture_filename()` 真机命名；adapter 零渲染参数状态（分辨率/光照/材质/畸变/任务卡纹理每帧从 RenderSnapshot 直传）
- `render/snapshot.py` — 冻结值对象：`WorldRenderSnapshot`（`as_view_dict()` 与 panel_view 同构）、`CameraFrame`、`RenderSnapshot`（world+camera+lighting+wrist_light+materials+distortion+card_textures）、`CardSnapshot`；只描述结构，不做 I/O/配置加载/adapter 选择
- `render/state.py` — `RenderState` 渲染参数唯一运行态：环境光档 id、{surface: 档案名}、畸变五系数；构造注入共享 `CardTextureService`；`view()` 只读视图 + `set_lighting/set_material/set_distortion` + `snapshot(world, camera)` 两阶段（锁内组装、锁外解码 card_textures）；腕部光不在此（真值 = `world.toolhead.light_on`，DO_00 协议为源）
- `render/capture.py` — `CaptureService`（world/state/camera/renderer 全构造注入）：`prepare()`/`render()`/`render_jpeg()` 每次原子组装快照出图；`_renderer_lock` 帧锁序列化 adapter 调用；`replace_renderer()` 档位热切唯一换入通道（锁外 prepare 候选 → 帧锁内原子交换 → 锁外 close 旧实例）；`close()` 幂等
- `render/card_texture.py` — `CardTextureService` 任务卡图片解码/规范化/占位卡全仓唯一实现：`resolve(slot, encoded)` → `CardTextureSnapshot`（rgb8 + SHA256 fingerprint）、`validate_upload`（上传 422 闸）；无图 → 确定性占位卡；坏图抛 SimulatorError；实例锁 + 上限 8 FIFO 缓存；解码/哈希不得放 world 锁区间
- `render/materials.py` — 材质档案目录：`MaterialProfile` 冻结值对象 + `load_material_catalog`（扫描+校验唯一实现）+ `MaterialCatalog.profile/available`；`MATERIALS_DIR` 单一来源（web 静态路由 import 消费）
- `render/textures.py` — 表面程序纹理规范资源与可插拔生成器：family + spec_version → 不可变 `TextureMap`（物理米制 UV、R8/RGB8、fingerprint），paper/steel 等表面纹理由 Python 生成后随快照下发，两后端共享同一份字节
- `render/selection.py` — CAPTURE 渲染后端启动期选择唯一入口：`select_capture_renderer(config, page_url, initial_snapshot, probes=, factories=)`（backend=optix/webgl 严格单档不降级；auto = OptiX→webgl pathtrace→raster 分级，仅全部不可用才降级）→ 冻结 `RendererSelection(backend, renderer, profile)`（renderer 已 prepare，profile 仅 optix 非空）；probe 可用后构造/prepare 失败原样抛出；运行期无切换 API，改配置重启生效
- `render/availability.py` — `Availability` 冻结值对象 + 不可用码白名单（OptiX：not_installed/no_driver/no_device/unsupported_arch/driver_too_old；WebGL：edge_missing/playwright_missing/webgl2_missing/pathtrace_unsupported）；判可用后的构造/出图失败是后端故障必须抛错，不得伪装成不可用降级（ADR 0025 决策 2）
- `render/optix/` — OptiX 后端（import 本包即依赖 `simulator_optix` wheel，selection 懒导入）：`available.py::optix_available()` 消费 wheel 公开 probe_runtime 按结构字段分类；`params.py` snapshot→native 描述唯一映射（`static_scene_desc_from_snapshot`/`frame_desc_from_snapshot`/`texture_descs_from_snapshot`）；`renderer.py::OptixRenderer`（prepare 顺序固定 native→纹理同步→预热一帧；换图走纹理指纹增量链，不重建场景）；`profile_service.py::OptixProfileService`（本包唯一不依赖 wheel 的模块）——面板「OptiX 渲染档」唯一业务入口，view/apply/save/reload 四方法，apply 经 `CaptureService.replace_renderer` 帧边界热切，saved 每次从 load_render_config 重读
- `render/webgl/` — WebGL 出图后端：`renderer.py::WebGLRenderer(SceneRenderer)`（构造 page_url/engine/pt_samples/capture_timeout_ms；纹理增量同步：只为指纹变化的槽生成 `CardTextureUpdate` 随 capture 原子下发）+ `browser.py::HeadlessBrowser`（常驻 headless Edge，playwright channel="msedge"，专属工作线程持有同步 API）+ `protocol.py::CapturePayload`（含 `card_texture_refs`，像素不进载荷）+ `available.py::webgl_available()`（读出图页 `window.__renderCapabilities`；pathtrace 只探硬件、SwiftShader 只进 raster 末档；`probe=` keyword-only 注入缝——缺省走真实 `_probe` 含 playwright 在场检查，注入替身跳过检查，测试不 monkeypatch 私有函数 #1150）
- `motion/motion_executor.py` — `MotionExecutor` deep module：五档 `MOTION_PROFILES` 时长模型、约 20Hz 插值步进（位置线性 + 四元数 slerp）写 move_flange、碰撞钳制（回退到碰撞前最后无穿透位姿，`MotionOutcome(status="clamped")`）、STOP 与运动串行锁；接口 `async move_to(target, gear) -> MotionOutcome{completed|stopped|clamped|out_of_radius}` + `exclusive_window()` 场景写入独占窗口（持运动锁，窗口内新运动排队不启动——「无在途运动」由持锁事实保证，issue #1098）+ `busy` 只读快照（409 快速失败判定）；`time_scale`/`step_hz` 构造参数；TCP 与面板复用同一实例
- `net/ascii_sanitize.py` — ERROR 回执命令回显消毒唯一实现 `sanitize_command_echo`（空命令回 EMPTY，非 ASCII 字母数字/_/- 一律 ?）：robot/vision 两个 TCP 服务端共用，非 ASCII 输入解码出的 U+FFFD 原样回显会让 ascii 编码炸掉（#1096）；tools/vm_smoke_server 的同名逻辑因独立分发不 import 本包
- `net/robot_server.py` — 仿真机械臂 TCP 服务端薄 adapter（连接与生命周期骨架继承 `net/tcp_line_server.py::TcpLineServer`）：与 robot/client.py 全协议兼容（LF 一问一答，覆盖 MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES；STOP 为仿真侧扩展命令）；命令注册表 `_MOTION_SPECS`（运动命令）+ `_SIMPLE_HANDLERS`（其余）——新命令接入 = 一条表项；MotionOutcome 映射：completed/clamped → OK（碰撞钳制永不回错误码，ADR 0019 决策 5）、stopped → ERROR,STOPPED、out_of_radius → ERROR,IK_FAIL；`SPRING_OVERTRAVEL` 为协议保留字段，引擎时代不触发；碰撞超限只写 sim 内部日志，不进协议响应；未知命令回显经 `sanitize_command_echo` 消毒、超长无换行帧回 `ERROR,LONG_LINE` 后断连（#1096：异常不外泄，每条输入必有 ASCII 回执，行为在骨架）；`create_robot_server(world, host, port, time_scale=...)` 工厂，runner 可显式注入执行器
- `net/tcp_line_server.py` — `TcpLineServer` 一问一答行协议 TCP 服务端骨架唯一实现（#1101，与 Agent 侧 `embodied_agent/net/tcp_line_client.py` 镜像对称）：readline 读写循环、超长帧回执断连（#1096）、`close_clients` 全量断连（#1100）、`start`/`close`/`async with`/`port`；ascii 编码统一在骨架（#1096 事故点：encode 抛错曾外逸成裸断）；协议报文构造/回执格式归子类（ADR 0017 决策 3 两侧各自维护，e2e 锁字节），子类钩子 `_handle_line`（一行 → 含行结束符完整响应）+ `_long_line_response` + `_log_started`
- `net/vision_server.py` — 仿真视觉 TCP 服务端（连接与生命周期骨架继承 `net/tcp_line_server.py::TcpLineServer`）：VmClient 兼容（CRLF 一问一答）；CAPTURE 调注入的 `CaptureService.render_jpeg()`，按 `capture_filename()` 写 image_dir（保留最新 50 张删最旧），回 `SUCCESS;0;CAPTURE;`；渲染后端故障回 `FAILED;0;CAPTURE;` 且连接保持（#1104：记 exception 栈，不令异常逃逸成裸 EOF）；PING 与未知命令回 `ERROR;0;<CMD>;`（回显经 `sanitize_command_echo` 消毒）；超长无换行帧回 `ERROR;0;LONG_LINE;` 后断连（行为在骨架）；`capture_fail` 故障注入回 FAILED 不写图；`arm_fail_next_capture()` 一次性运行时注入（置位后下一次 CAPTURE 回 FAILED 并自动解除，#1403 面板裁判端点消费，与常开 `capture_fail` 正交并存）；渲染与存图（mkdir/写盘/glob/unlink，#1099）均放 `asyncio.to_thread`；`create_vision_server(capture, image_dir, host, port)` 工厂
- `store/layout_store.py` — `LayoutStore` 布局存档唯一文件 I/O 层：SimWorld 静止快照 ↔ `<root>/<布局名>/`（layout.yaml + 卡片图片 `card<slot>.<ext>`）+ `last.txt` 指针（read/write/clear）；`snapshot`/`save`（同名覆盖）/`load_data`（严格校验，报错带路径）/`apply`/`list_layouts`/`delete`；`_NAME_RE` 命名白名单防路径穿越；`sniff_image_ext` 魔数嗅探全仓唯一实现；root 缺省 `data/sim_layouts/`（`LAYOUT_DIR_DEFAULT`）
- `web/app.py` — `create_panel_app(world, preview_capture, executor=None, layout_store=None, render_state=None, card_textures=None, optix_profiles=None, fail_next_capture=None)` FastAPI 组合根：注册 `web/routes/` 6 域路由 + SimulatorError 全局 handler（→409）+ `/materials/` 与 `/` 静态挂载；`PanelContext.scene_write_window` 场景级写入统一独占前置（占运动通道 + 令动画让位，issue #1098，消费者：重物化调参/重置为文件值/载入布局/随机/重置）；`fail_next_capture`（#1403）为一次一采图失败注入控制器工厂（`FailNextCaptureController` 协议，实现 = vision server；panel app 构造早于 vision server 创建，runner 经 lambda 晚绑定）；`PANEL_DEFAULT_HOST="0.0.0.0"`、`PANEL_DEFAULT_PORT=8090`；REST 快照/裁判操作/机械臂控制/场景锁 + 腕部相机 JPEG，V1 轮询不上 Socket.IO
- `web/routes/` — 6 域路由，每域 `register_xxx_routes(router, ctx)`：`scene.py`（视图/画面/拖拽/随机重置/任务卡/场景锁，14 端点）、`layouts.py`（布局存档，4）、`render.py`（环境光档/材质/畸变/OptiX 档位，12）、`panel.py`（吸盘/扶正/yaw 步进/一次一采图失败注入，7 端点——含 #1403 裁判模式 `GET/POST /api/panel/fail_next_capture`：POST 置位后下一次视觉 TCP CAPTURE 回 FAILED 并自动解除，GET 查询 armed；不改世界状态故不受场景锁约束，未接线 ok:false）、`arm.py`（点动/直达，2）、`mount.py`（工具头安装参数，4）；端点清单见各模块 docstring
- `web/yaw_animator.py` — `YawAnimator` 旋转步进动画执行器（面板观感服务对象，web 层）：恒角速度 `YAW_ANIM_SPEED_DPS=90°/s`、下限 `YAW_ANIM_MIN_DURATION=0.15s`、`YAW_ANIM_STEP_HZ=30Hz` 逐小步真实推进世界（中间帧即真实状态）；打断续转（停止代际）、`stop_and_wait()` 供场景级写入端点前置让位；SimWorld 保持纯同步，world 子包无 asyncio 纪律不变
- `web/static/` — 无构建 three.js 静态前端：`app.js` 启动装配 + `controllers/`（observers/drag_select/arm_panel/mount_panel/render_controls/panel_actions/layout_panel，各 `init(state, deps)`）+ `panel_logic.js` 纯逻辑（node 单测）+ `panel_state.js` 共享轮询态 + `pump_audio.js` 泵音 + `index.html`/`capture.html`/`capture.js`（出图页暴露 `window.__capture({payload, texture_updates})`，渲染零网络请求）+ `scene/`（`index.js` 场景骨架与 renderCapture 按 engine 分支、`entities.js` 六色 RGB 单一颜色源、`camera_box.js` 相机盒安装姿态四元数纯函数（RPY Z-Y-X 序，与 Python rpy_to_quaternion 对齐，消费 rz，#1113）、`camera_math.js` 相机矩阵纯逻辑、`coords.js` 工作台局部系→托盘局部系逆 yaw 变换唯一实现（applyView 槽色块与 tray_print 版式同调，#1118）、`lights.js` 双光源 `LIGHTING_PRESETS`、`distortion.js` 畸变 GLSL 后处理、`materials.js` 材质档案消费、`card_texture.js` 任务卡纹理缓存、`surface_texture.js` 表面纹理缓存、`pathtrace/`（index/lights/post 路径追踪引擎）、`post/`（finish.js 收尾 + tone_map.js/tone_map_math.js Neutral tone mapping 双实现）、`textures/`（prng/grain/tray_print 程序纹理））；three / three-gpu-pathtracer / three-mesh-bvh vendor 已入库 git 跟踪

## 一键启动

```bash
embodied-sim [--host 0.0.0.0] [--robot-port 8888] [--vision-port 8000] [--panel-port 8090]
             [--seed N] [--image-dir PATH] [--time-scale 1.0] [--capture-fail]
```

- 端口/image_dir 默认值取自 SimSettings（`.env` 实时加载）；`.env` 把 `ROBOT_HOST`/`VISION_HOST` 改为 `127.0.0.1` 即完成与 Agent 的对接（`embodied-agent serve`）。
- 面板地址 `http://127.0.0.1:8090`；`--seed` 同种子完全复现布局与渲染噪声；`--time-scale` 加速运动墙钟；`--capture-fail` CAPTURE 故障注入。
- 工具头安装参数（相机六参数 + 畸变五系数 + 吸盘下垂/倾角/静止长度，ADR 0018）从仓库根 `simulator.yaml` 加载，缺失取内置默认；面板调节即时生效不自动落盘，「保存」写回 yaml（ruamel 保留注释）、「重置为文件值」重读；不进 `.env`、不走 CLI。
- `lighting:`/`materials:`/`render:` 三节只作启动初值，面板/API 切换只改 RenderState 运行态不写回 yaml；畸变、工具头安装参数、OptiX 档位经显式「保存」写回。
- 布局存档在 `data/sim_layouts/`（`data/` 已 gitignore），启动自动恢复 last 指针指向的布局，无存档或损坏回默认布局。
- Ctrl+C 优雅退出：三件套全部关闭、端口释放。

## 坐标约定

坐标轴向、角度符号、转换链路以 `docs/design/coordinate-system.md` 为权威，本文不重复：

- 基坐标系原点在基座中心底面 (0,0,0)，单位米；法兰位姿复用 `robot_protocol.pose` 的 RobotPose（四元数 qw,qx,qy,qz），法兰朝下工作姿态 `(0,1,0,0)`。
- 工作台位姿（x, y, yaw）在基坐标系；方块/托盘/任务卡位姿全部挂工作台局部系，局部系 ↔ 基系纯 yaw 平面刚体变换实现在 `world/coords.py`，yaw 逆时针为正。

## 关键语义

- **实体 = 引擎刚体的视图（ADR 0019）**：引擎是位姿与碰撞唯一权威；实体缓存 x/y/yaw/z（局部系 + 底高）由引擎 3D 位姿投影——写入镜像 `physics.set_pose`，读取投影回读；被吸方块随动由 weld 约束承担；工作台位姿变化须调 `sync_entities_to_engine()` 整体重镜像。
- **泵开关吸附判定**：GRIP=开泵、RELEASE=关泵（TCP 与面板同源，幂等恒回 OK）；泵开期间在 `SimWorld.step` 收敛点持续判定，两条件同时满足才吸附：引擎接触 + 吸嘴尖投影圆（唇边 9mm）完全落入方块顶面；未吸到返回 None，不报错。
- **放下**：unweld + `RELEASE_SETTLE_STEPS` 沉降落定；允许放错颜色（color_matched=False，暴露 agent 失误）。
- **运动碰撞钳制（ADR 0019 决策 5/6）**：插值每步判引擎接触，预期内接触（吸盘轴向夹角内 `MOTION_COLLISION_AXIAL_COS=0.7`、压缩量未满）豁免；碰撞回退到碰撞前最后无穿透位姿并按到位语义回 OK，永不回错误码；超限（穿透/力超 `simulator.yaml` `collision` 节阈值）只写 sim 内部日志；机械臂连杆不建碰撞体。
- **工作半径**：move_flange 校验目标到基座原点距离 ≤ `AUBO_I5_WORK_RADIUS_M`=0.8865m（单一实现在 `robot_protocol.limits`），越界抛 WorkRadiusExceededError。
- **snapshot 红线**：对外字段一字不改（方块 x/y/yaw 为引擎投影，不新增 z/翻倒字段；结构由 test_world_model schema 对比测试守护）；内部信息走 `panel_view()` 自有面板通道（含真实 z 与翻倒四元数）。
- **rematerialize**：工具头安装参数运行时调节唯一通道（重建引擎场景并写回全部刚体 3D 位姿）；前提无在途运动——执法在调用方（场景级写入统一经 `PanelContext.scene_write_window` 持运动锁独占，issue #1098；调参/载入端点另有运动中 409 快速失败）；reset 复用（`reset_to_default`，世界对象身份不变，mount 缺省 = 保持当前安装参数不回退内置占位，#1165；显式传 mount 整组还原）。
- **渲染语义**：方块 = 白坯本体 + 局部 +Z 彩色贴纸面（组形态，两引擎共用；翻倒后彩色面随体转向、视觉检不到属合理行为）；六色用对准 `vision/opencv/detector.py` DEFAULT_THRESHOLDS 色域中段的纯色；渲染不改变世界状态。
- **双光源正交**：环境光档住 RenderState（面板/API 切换），腕部光真值 = `world.toolhead.light_on`（DO_00 协议独占写）；两层级互不联动，切环境档不回写 light_on。
- **隐形围栏**：工作台边缘四堵 mocap 墙恒启用，墙内侧面贴 `±TABLE_HALF_EXTENT` 渲染边界（墙中心外移半墙厚，#1092：钳制写入零穿透），随工作台 yaw 旋转；工具头经 contype 隔离不受影响；拖拽落点一律经 `clamp_point_to_fence` 钳制（工作台自身拖拽除外）；方块拖拽落高按整块 footprint 与板矩形相交判定（压板边/板角落板面高度，#1092）；扶正/yaw 步进受场景锁与持有中拒绝约束。
- **拟真渲染**：CAPTURE 缺省 backend=auto（OptiX 首选 → WebGL pathtrace → raster 分级）；设计思想/调参方法论见 `docs/design/12-simulator-realistic-rendering.md`。

## 测试

测试在 `tests/simulator/`（pyproject `testpaths=["tests"]`；全量 `uv run pytest tests/`，单块快跑 `uv run pytest tests/simulator/ -v`；skipif 登记见 tests/AGENTS.md）：

- 世界/物理/运动/TCP/存档：`test_world_model.py`（schema 对比守护 snapshot 红线）、`test_world_coords.py`、`test_world_ops.py`（围栏/扶正/yaw 步进/拖拽钳制）、`test_physics_world.py`、`test_motion_executor.py`、`test_robot_server.py`、`test_vision_server.py`、`test_layout_store.py`、`test_panel_layouts.py`、`test_e2e_assembly.py`、`test_mount_config.py`（各节 loader 与 save_* 单测）
- 面板端点：`test_panel_app.py`、`test_panel_arm.py`、`test_panel_mount.py`、`test_panel_lighting.py`（双光源正交 + 反向不打通）、`test_panel_materials.py`、`test_panel_distortion.py`、`test_panel_ux.py`（grip/release/扶正/步进/拖拽钳制）、`test_panel_optix_profile.py`、`test_yaw_animator.py`、`test_sim_cli.py`（runner 生命周期/启动恢复/接线断言，注入 testkit 替身）
- 渲染共享件：`render_testkit.py`（`FakeJpegRenderer` 只伪造浏览器 I/O + `make_capture_service` + `assert_card_quadrant_orientation`）；`render/contract.py` 为 WebGL/OptiX 单点业务契约（非收集文件），由 `render/webgl/test_webgl_renderer.py`（raster）/`test_pathtrace_renderer.py`（PT）/`render/optix/test_optix_gpu.py`（quality 档契约 + 四档性能矩阵与纹理闸，红线 mean ≤200ms/P95 ≤220ms）消费；`test_renderer.py` 锁 camera 投影数学 L0（issue #752）与 `capture_filename` 真机命名、RenderState/CaptureService 行为
- WebGL：`render/webgl/test_webgl_renderer.py`/`test_pathtrace_renderer.py`（真实 headless Edge，`webgl_available()` skipif）、`test_protocol.py`（无 skipif，序列化契约）、`test_texture_sync.py`、`test_vision_webgl.py`、`test_webgl_available.py`（`webgl_gpu` 串行组）、`test_webgl_fallback.py`（分级降级编排，probe 注入缝，无浏览器可跑）；`render/test_selection.py`（注入 probes/factories，无浏览器依赖）、`render/test_card_texture.py`、`render/test_state.py`、`render/test_textures.py`
- OptiX：`render/optix/test_optix_available.py`、`test_params.py`、`test_optix_renderer.py`（需 optix extra，importorskip/find_spec 守卫整体跳过）、`test_optix_gpu.py`（`pytest.mark.optix_gpu` + `xdist_group("render_gpu")` 与 WebGL GPU 同组串行；`-m "not webgl_gpu and not optix_gpu"` 快速通道）
- 前端纯逻辑（node 内置 test runner，pytest 不收集 .mjs）：

```bash
node --test "tests/simulator/panel_js/*.test.mjs"
```

  覆盖 panel_logic / panel_arm / panel_mount / panel_ux / scene_math / scene_camera_box / lighting / materials / distortion / lights / textures / card_texture / surface_texture / optix_profile / tone_map / post 各 `*.test.mjs`；`three_vendor_loader.mjs` 为 vendor three 动态 import 共享装载器（vendor 缺失时相关用例整体 skip）。运行方式与真浏览器人工验证清单见 `web/README.md`。
