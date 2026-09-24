# vision/ — 视觉模块

一句话定位：VisionMaster（VM）/MVS SDK 双采图适配器 + VM/OpenCV 双检测后端，统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

`vm/` 子包收 VisionMaster 协议族，消费方直连 `vision.vm.*` 文件路径，零转发层：

- `vm/client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发，不解析协议
- `vm/adapter.py` — VmDetectAdapter：VM 检测结果（相机系 mm）内联解算为基坐标（米）——拍照位姿 + 偏移(mm→m) + 相机→吸盘平移，Z 取 `work_z`；忽略 waypoint/plane
- `vm/task_image.py` — 任务拍照阶段展示的类型与窄观察端口：`TaskImageStage`（业务拍照阶段 kind + label/payload，供 GUI 展示）、`TaskImagePresentationPort`（VisionService 图片阶段上报的窄观察缝）、`image_stage_scope`（阶段上下文）；任务 name 兼作 task_image 会话 kind
- `vm/protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名查 `_PROTOCOLS` 表实例化；`VmProtocolError` 协议层异常
- `capture.py` — 采图接缝：`FrameSource` Protocol、`VmFrameSource` 适配器与 `FRAME_SOURCE_FACTORIES` 显式注册表；采图后端只在组合根装配
- `mvs.py` — `MvsFrameSource`：海康 MVS SDK GigE 相机直连采图；惰性独占打开、断线重连先释放旧会话、软件触发、JPEG 原子落盘、序列号/IP 唯一选机、SDK 阻塞调用线程卸载、探活失败原因落日志（`mvs_probe_failed`）；厂商 Python 封装从外部安装目录加载，不入库；需 MVS SDK ≥ 4.8（4.8.1.2/5.0.0 实测通过；≤3.x 旧封装缺 `MV_CC_GetImageBuffer`/`MV_CC_SaveImageToFileEx2` 且按裸名加载 DLL 在 Python 3.8+ 必失败）
- `backend.py` — 检测后端接缝：只保留 `DetectBackend` Protocol，由 `VmDetectAdapter` 与 `OpenCVDetectBackend` 两个真实 adapter 实现
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）；`find_block_detailed`/`find_tray_detailed` 带 `hint_xy`/`exclude_near` 参数，由调用方显式传入建图先验与排除点；抓放目标高度组装公共方法 `build_pick_target(block, *, press_m)` / `build_place_target(tray)` / `block_top_touch_z()`（z = 台面触摸 + 块高 − 下压 / 槽底 + 块高 / 台面触摸 + 块高；press_m 是 config 热更新量故显式传参、服务不持 config；组装数学在模块级纯函数 `assemble_pick_target`/`assemble_place_target`/`assemble_block_top_touch_z`，测试替身直接复用不复制公式）；同色候选排除/选择算法在模块级纯函数 `select_candidates`（含 20mm 就近排除 + hint 最近选择 + 全排除/多候选分支，测试替身 `FakeCompensationVision` 与生产共用，不复制规则）；OpenCV 特有的证据、多色、就绪检查与台面存档能力封装在实现内部；`confirm_placed` 空检出双帧确认（首帧空则重拍复核，两帧皆空才判成功）；台面模型（已放置/占用/建图先验/板位姿裁决）归 `agent/workspace.py` 的 `AssemblyWorkspace`，VisionService 不持有任务状态；**等高任务几何接口（issue #1813 工包 C）**：`geometry_snapshot()` 冻结任务几何 / `validate_geometry()` 指纹校验（不符抛 `GeometryChangedError`）/ `surface_tasks_available()` 能力查询（VM 后端 False，任务预检用）；`find_block_on_surface`（`select_unique_candidate`：多候选无 hint 判 ambiguous 不用任意第一项）/ `measure_block_on_surface`（双帧复核 + 层判别 + 复检门 10mm 中心（#1859 自 1mm 放宽）/2° 角差/足迹越界；入槽复检经 `reference_angle_deg` 传当步槽建档角走 2° 角差门——#1892：放置 yaw 改用槽实测角后复检同口径闭环），`SurfaceMeasurePolicy` 构造注入；层判别证据门同经构造参数 `surface_evidence_policy` 注入——检测角点系统偏差 1~3.5mm 的现场校准通道，主测量链路真实消费；空检出受控回退（#1891）：档案链空检出时同帧 DEFAULT_ONLY 复检 + expected±20mm 唯一候选才采纳，`SurfaceMeasurement.fallback` 记录来源）；复检判失败打 `recheck_failed` 四值结构化日志（expected/measured/distance/容差，#1889）/ `detect_blocks_on_surface`（板观测多色单拍）/ `build_stack_target`（委托 surface_geometry 纯层）/ `inspect_source_origin`/`inspect_carried_block`（算法在 opencv/origin_inspection，to_thread 卸载；均挂 @logged，参数/结果走 `__log_summary__` 稳定摘要）
- `models.py` — VisionObject/BlockObject/TrayObject 数据类（携带绝对坐标、capture_pose，可产出 PickTarget）
- `opencv/backend.py` — OpenCVDetectBackend：组合 `FrameSource` + detector + 全局相机模型 store 不可变快照，像素级检测委托 `DetectionService`；按 plane 语义解算（`None`=逐检测单目估高，`PLANE_SLOT_FLOOR`=槽底存档平面），1° 朝向闸（拍照朝向 vs 标定基准）；槽检测遇平面存档缺省抛 `PlaneNotCalibratedError` 明确业务错误（含空检帧），不静默用错平面；store 一律构造注入（组合根唯一生产实例）；**运行时畸变开关**：构造与 `load_all` 带 `distortion_apply: bool = True`（cli 组合根从 config 捕获注入，仅 .env 重启生效），加载与热更新（reload）经 `effective_camera_model` 走零畸变等效视图（store 层单一实现，见 `../camera/store.py`）；单色 `detect_sync` 与多色 `detect_multi_sync`（一次 imread，issue #1028 复用 detect_all）两个同步检测入口都经 to_thread 跑，不阻塞事件循环；**等高任务几何表面入口（issue #1813 工包 C）**：`detect_on_surface`/`detect_colors_on_surface` 按冻结 `TaskGeometry` 的 `contact_z(surface)` 固定接触高度解算（已知支撑面定位，正式任务替代逐检测估高），入口与曝光后两道指纹闸（`_guard_geometry`，中途换版弃帧抛 `GeometryChangedError`）；解算循环抽取 `_solve_batch` 共享（估高/存档平面/任务表面三路单点）；`detect_on_surface_default_prior` 空检出受控回退两段（#1891/#1890：段 1 同帧 DEFAULT_ONLY；段 2 剥须真角点位置先验档 + 世界系方形门（四边 ±15%、aspect ≥0.90）；均 expected±20mm 唯一候选才采纳，`detect_sync` 带 `policy` 覆盖参数）；`detection` 公开只读（原位检查共享同一检测服务与颜色档案）
- `opencv/detection_service.py` — DetectionService：色块检测统一入口（构造注入 detector + color_profiles），显式 `SearchPolicy` 策略；`find_candidates` 供颜色标定页用（#1812：九色扫描、六色先入去重集防新色抢占既有色猜测、均匀面积过滤按**归一化面积**=面积/该色顶面边长²比较，30/28mm 同面口径一致、第二层块不被面积排除）；多色 `detect_multi` 一次预处理多色共享（issue #1028：detect_all 生产接线，策略语义逐色保持、档案空检出补旁路告警）；`_arbitrate_coincident` 跨色同块仲裁（#1871）：轮廓交叠率 ≥ `ARBITRATE_OVERLAP_RATIO` 的跨色认领视为同一物理色块（相邻分立块交叠趋近 0 不受影响），按块中位 HSV 到各认领色域（档案优先、默认阈值回退）的距离裁输家——入库改用户断言制（废除 #1864 默认域拦截）后的串色防护，数学在 `color_arbitration.py`
- `surface_geometry.py` — 等高任务几何纯层（issue #1813 工包 C）：`ObservationSurface` 四表面词汇（源区块顶 T+H / 槽面 S / 底层块顶 S+H / 二层块顶 S+2H，接触高度=杯尖触该面时法兰 Z）、`TaskGeometry` 冻结快照（`build_task_geometry` 从 StoredCameraModel 单点构造，平面缺档/块高非正显式报错）、`GeometryChangedError`（指纹失效）、`assess_block_surface` 层判别（期望层边长 RMS + 替代层优势门；青/粉/棕无 SLOT 假设；证据不足 layer_unresolved 不伪造置信度）、`stack_target` 叠放目标（z=承载顶+块高）、`point_in_convex_polygon` 全仓唯一包含判定、`OriginReference`/`CarriedObservationFrame`/`SurfaceMeasurement`/`SupportFootprint` 数据契约；零 I/O 不持任务状态，期望点/已放关系由调用方传入
- `image_selector.py` — 拍照图片目录最新图选择原语 `latest_capture_image`（唯一实现，issue #1029）：glob `00_*.jpeg`/`00_*.jpg` 按文件名倒序取最新，无图返回 None；VmClient（无图 → `""` 轮询中间态）与 OpenCVDetectBackend（无图 → FileNotFoundError 终止态）两处 `_latest_image` 均为其一行语义包装，VM 命名规则变化只改本文件
- `opencv/detector.py` — ColorDetector：HSV 颜色块检测管线（九色同逻辑，仅阈值不同，默认阈值 `DEFAULT_THRESHOLDS`——六色既有阈值 + 青/粉/棕仿真初值（以 simulator 渲染 RGB 中心转 HSV 留裕量，#1812，现场以档案采样为准，本表不宣称现场标定）；色相上与相邻六色同族，真实区分靠观察位档案）；预处理首道 = **参照白点归一**（ADR 0031，见 `white_point.py`，采样/检测/仲裁同在归一化空间）；`detect_all(img, colors, profiles)` 一次预处理多色共享，与逐色 `detect` 逐位等价；`default_ranges(color)` 默认阈值段读取（跨色仲裁回退域，#1871）；档案放宽档 `_relax_sv` 只放宽 S/V 下限、**保留 V 上限**（#1864：V 上限承载色间亮度分界——紫/粉、橙/棕靠 V 互斥，取消上限会让紫档案吃掉粉块）；泛白补强档（#1890/#1891/#1918：S 下限直降 5 捞「Hue 在窗内、S 被洗掉」的块，**与严格/放宽档并联取并集**——原三级全空才启用，严格档命中干净槽色块即提前返回会让洗白块永远轮不到；**定向孔洞填充** `_fill_specular_holes` 只填被色域完整包围、V 不越互斥上限、H 在窗或 S 低的内部孔洞，边界一像素不动，救同轴光照下的中心反光空洞，`solid_only` 实心门保留拦截填不上的 V 互斥空环）；`detect_prior` 位置先验检测（#1890：档案严格范围+面积窗不变，方形门失败时
  剥须取真角点——透视梯形+细须毁形的块，实证真角点解算回 30mm 正方形；只供
  受控回退调用，调用方必须再做位置门+世界系方形门：四边块边长 ±15% 且世界
  aspect ≥0.90）
- `opencv/color_arbitration.py` — 跨色同块仲裁纯数学（#1871）：`hsv_domain_distance` 单 HSV 点到颜色域的归一化距离（色相 0-179 环形取最近端、S/V 线性，域内 0）、`median_hsv_in_polygon` 检出四角多边形内中位 HSV（与采样同源：高斯模糊后转 HSV）、`arbitrate` 赢者通吃（距离最近者胜，并列时有档案者胜、再按字母序稳定）；区分依据是现场自采档案——两色越相近，两份实样的分界越准（2026-09-19 真机实测：粉 (172,137,168) 距粉档案 0、距红域环形色相差 → 判粉）
- `opencv/origin_inspection.py` — 源区原位检查与携带检查（issue #1813 工包 C）：`inspect_source_origin` 四态裁决（empty/original_present/blocked/unknown），主入口只编排，判定拆为 `_restore_origin_region`/`_reference_band_background`/`_judge_candidate_occupation`/`_judge_background` 子函数（#1823）——基准帧块顶轮廓按 SOURCE_BLOCK 还原世界 XY 再投台面 T 得当前帧 ROI+环带（不拿原始像素轮廓当台面 footprint）；基准帧环带内界取块体剪影凸包 `_block_silhouette_px`（世界足迹四角在台面 T 与块顶两高度重投影取凸包，竖直棱柱针孔投影的精确剪影，任意相机倾角成立，斜装视差溢出不靠缓冲吸收，#1823）、环带 Lab 稳健中位/MAD 背景证据、候选占用/原色原规格（与基准轮廓解算边长比较，检测角点系统偏差自吸收）/归一化背景比较、足迹内连续非背景连通域判 blocked；`inspect_carried_block` 同姿态横向基线两帧比较（随工具像素保持 vs 台面模型位移），基线不足/候选出视野不假确认；工程初值 `OriginInspectionPolicy`/`CarriedInspectionPolicy` 构造注入；CPU 密集，VisionService 经 to_thread 调用
- `opencv/lighting.py` — 光照自适应预处理：`boost_saturation_if_washed`（洗白场景 S 通道 ×5 增强）与 `BOOSTED_CLOSE_KERNEL`（增强时换大闭运算核）；只作用于默认阈值路径，判定在参照白点归一之后（无纸恒等场景行为与原先逐位一致）
- `opencv/white_point.py` — 参照白点逐帧归一（ADR 0031）：画面内低 S 高 V 大面积台面白纸像素逐通道中位数 → 固定参照亮度的 BGR 增益回乘，相机自动曝光/白平衡漂移与现场换灯在归一化空间抵消；纸像素占帧 <1% 原样恒等（交棒洗白增强链）；检测 `_preprocess` / 标定采样 `sample_color_region` / 仲裁 `blurred_hsv` 三缝共用同一实现
- `opencv/homography.py` — HomographyModel：纯数学模型，只负责单应性求解、像素 → 世界坐标与角度变换；不持有层身份、工作高度、文件存储或热更新生命周期；角度规范化复用 `robot_protocol.placement_math.canonical_angle_from_corners` 共享原语（2 方向 4θ 合并，`min_resultant=None` 关闭守卫）
- `opencv/touch_estimate.py` — `estimate_touch_zs`：逐检测面积口径估平面接触 z（掩码像素面积 + 质心二分反解；估高越界返回 None 跳过该检测不中止整帧），`GlobalCameraModel.estimate_plane_touch_z` 的逐检测批处理包装；OpenCV 后端解算与平面标定会话（calibration→vision 单向合法）共用此单点实现
- `../camera/model.py` — GlobalCameraModel 全局相机模型：固定朝向下单应结构列（h3 = h3_ref + t·w − Δx·h1 − Δy·h2，对相机平移与目标面接触高度严格线性，针孔+去畸变下精确）；多档扫点结构化 DLT（12 未知量跨档共享）+ Nelder-Mead 畸变自标定（k1,k2,p1,p2；焦距标称、主点画面中心）；`transform`/`transform_points`/`world_to_pixel`/`transform_angle` 与单目估高 `estimate_plane_touch_z(area_px, center_px, *, capture_pose, size_mm)`（面积口径）；`calibrate` 是唯一求解入口。vision 与 calibration 双向消费的公共下游，详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../camera/store.py` — CameraModelStore：全局相机模型单文件持久化（`runtime_config/calibration/camera_model.json` = 模型 + 平面存档 PlaneArchives(槽底/台面接触高度) + revision 指纹），「写入即通知」订阅广播（单订阅者异常不阻断），订阅者（vision 热更新/placement_compensation 刷新/杯偏心刷新）全部在 cli 组合根注册，详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../calibration/placement/correction.py` — 放置高度偏移持久化（`runtime_config/calibration/placement_correction/place_height.json`）与标定指纹解析（手动六自由度样本机制已退役，issue #594）
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `runtime_config/calibration/colors/{waypoint}.json`；采样前参照白点归一（ADR 0031，与检测同空间）+ 两路径（轮廓/手动矩形）统一中位数多数派过滤（高光离群像素不毒化样本）；`COLORS_CONFIG_ITEM` 现场配置项描述符（colors 目录补建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配）

## 关键约定

- **采图后端注入**：`config.vision_capture_backend`（`"vm" | "mvs"`，.env 用 `VISION_CAPTURE_BACKEND`）在 `cli.py` 组合根经 `create_frame_source()` 注册表装配，默认 `vm`。`OpenCVDetectBackend` 只依赖 `FrameSource`，不依赖 `VmClient`。不自动降级；失败明确上浮，由操作员改配置并重启切换。
- **有效组合**：`vm + vm` 为完整 VisionMaster 方案；`opencv + vm` 为既有 VM 采图/OpenCV 检测方案；`opencv + mvs` 为 SDK 直连方案。`vm + mvs` 启动时拒绝，避免两个程序争抢相机。
- **MVS 设备选择**：优先按 `mvs_camera_serial`，也可按 `mvs_camera_ip`；两者同时配置时必须匹配同一台。均为空时仅接受恰好一台 GigE 相机，多台或零台明确报错。`mvs_python_path` 为空时从 `MVCAM_COMMON_RUNENV/Samples/Python/MvImport` 推导。
- **后端注入**：`config.vision_backend`（"vm" | "opencv"，定义于 `src/embodied_agent/config.py`，.env 用 `VISION_BACKEND`）在 `src/embodied_agent/cli.py` 组合根处切换——opencv 走 `OpenCVDetectBackend.load_all(store, ...)`（与组合根共享同一 CameraModelStore 实例），vm 走 `VmDetectAdapter(vm_client, config)`（解算算术内联于适配器）。
- **后端能力封装**：`DetectBackend` 是两个真实 adapter 共用的唯一检测接缝。带证据检测、同帧多色检测、标定就绪检查与放置高度解析只在 VisionService 实现内部经 concrete OpenCV adapter 完成，调用方只使用 VisionService 的高阶接口；当前后端非 OpenCV 时调用带证据接口明确报错。`VisionService.color_calibration_available()` 按当前实际接线判断本地颜色标定能力。
- **装配位置先验颜色门**：`VisionService.position_prior_colors(required_colors)` 返回可建立装配位置先验的颜色。OpenCV 仅返回已有本地颜色档案的颜色；VM 无法由 PC 检查其内部颜色经验，视 VisionMaster 内部标定有效并保留全部请求颜色。该接口只约束先验采样，正式检测策略不变。
- **OpenCV 检测策略（显式化）**：`DetectionService.SearchPolicy` 定义三条策略，调用方必须显式选择，禁止静默退化。
  - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用。有档案且档案路径检出为空时，用默认阈值做一次旁路试检；旁路命中则记 warning「颜色档案疑似过期，请重新标定」（action=`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义。
  - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
  - `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**使用。
- **单例接线**：`cli.py` 组合根创建 `DetectionService` 全局单例，注入 `OpenCVDetectBackend.load_all()` 与 `create_router()`；`ColorProfileStore` 随该单例全局共享，标定页写盘与 OpenCV 后端/GUI 路由检测缓存一致。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角，且为 mod 90 折叠后的规范角 `[-45°, 45°)`。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
- **链路角色**：VM = TCP 服务端，PC = 客户端（PC 主动连出），CRLF 一问一答 ASCII；端口 = `config.vision_port`（默认 8000，.env 可配）。
- **全局相机模型与平面语义**：
  - 解算内核：固定朝向下 h1/h2 列不变、h3 列对「相机平移 + 目标面接触高度」严格线性（针孔+去畸变下精确非近似）——任意高度/任意站位（同姿态纯 XY 平移）拍照都按「拍照位姿 − 标定基准位姿」精确修正。
  - 逐检测 Z：方块/已放块的检测输出 (XY, Z, 角度) 三元组，Z 由 30mm 顶面面积先验当帧单目估出（面积口径）；槽色块检测用存档槽底平面（`PLANE_SLOT_FLOOR`），XY 精度稳定不随帧抖；抓取下降以 `grip_press_m` 下压量过检测 Z，该量语义为吸盘弹簧安全余量（GUI 设置页可调）。
  - 链路签名：`DetectBackend.detect(..., plane=None)` 携带平面语义，`VmDetectAdapter` 忽略该参数（VM 无模型概念，Z 取 work_z），`OpenCVDetectBackend.detect_with_evidence(..., plane=None)` 在 VisionService 内部用同一语义。`detect_trays` / `find_tray` / `find_tray_detailed` / `confirm_placed` 走 `PLANE_SLOT_FLOOR`；块检测走逐检测估高。`CalibrationNotReadyError(reason)` 单参。
  - 等高任务几何链路（issue #1813 工包 C）：正式 OpenCV 任务以已知支撑面定位——`geometry_snapshot()` 冻结 `TaskGeometry`（一次 `backend.stored_model()` 快照，T/S 来自 PlaneArchives、H = anchor_touch_z − S、指纹现行口径），检测/测量/复检/原位检查全链路持同一快照；模型/平面换版 → `GeometryChangedError`（恢复同样校验，跨版本混用被 backend 双道指纹闸禁止）；`detect_on_surface` 的 batch.plane 字段填 `ObservationSurface.value`（source_block/slot/support_block/stack_top）；非槽检测的 30mm 面积估高路径**保留**（校准交叉校验用，不同能力非兼容层），但正式任务不允许用旧面积解算作新流程失败的 fallback；VM 六色 N+0 旧路径保留，`surface_tasks_available()` 为任务预检暴露能力查询（接线归 D/E）。
  - 存档缺省语义：模型已发布但平面存档未标定（模块 1 完成、模块 2 未做）的窗口期，`PLANE_SLOT_FLOOR` 槽检测遇 `plane_archives=None` 抛 `PlaneNotCalibratedError`（「平面未标定，请先完成平面标定」，含空检帧，GUI 可见），不静默用错平面；`plane=None` 逐检测估高路径不受影响。GUI 标定页经 `GET /api/calibration/homography/status` 的 `plane_calibrated` 展示平面标定状态。
  - `TrayObject.z` 语义：盘面接触高度（存档平面；槽位印刷与盘面同平面，槽无深度）；放置 z = z + 块高（全触摸链：anchor 块顶触摸 − 盘面触摸），由 `VisionService.build_pick_target` / `build_place_target` 单点计算（装配步/补偿学习/放置校正教学共用，调用方零取数）。`table_plane_touch_z()` 提供台面存档读取，`slot_floor_touch_z()` 提供槽底存档读取，`block_height_m()` 提供块高读取（未标定/VM 返回 None）；`block_top_touch_z()` 提供块顶接触高度（台面触摸 + 块高，归中双拍平面口径）。
  - 守卫：拍照朝向与标定基准差 >1° 拒绝解算（`ObservationPoseMismatchError`）；不设拍照高度上限闸。
- **协议扩展方式**：新增 `VmProtocolVn` 策略类并注册进 `vm/protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- VM 无全局模型/图像证据概念：VmDetectAdapter 的 reload/remove 是无参空实现；VisionService 在 VM 模式保持基础检测与逐色多次检测路径。
- **畸变与精度**：多档扫点含畸变自标定（Nelder-Mead 只解 k1,k2,p1,p2，焦距取标称、主点取画面中心），解算先去畸变再进模型；面积口径（掩码像素面积）把方块侧面色带导致的边界偏差降为对面积的二阶小量；抓取链路 `grip_press_m` 下压量即吸盘弹簧安全余量（GUI 设置页可调），以真机验收实测为准。
- 组合根通过 `DetectBackend` Protocol 注入后端；业务调用方面向 VisionService 高阶接口，不下转到具体后端类；concrete OpenCV adapter 的能力判断只留在 VisionService 实现内部。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
