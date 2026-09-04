# vision/ — 视觉模块

一句话定位：VisionMaster（VM）/MVS SDK 双采图适配器 + OpenCV 唯一检测后端（VM 颜色检测已随 #1333 退役），统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

`vm/` 子包收 VisionMaster 协议族（**仅采图链路**——颜色检测适配器 `vm/adapter.py` 与 `VmClient.detect_objects`、`VmProtocol.build_detect/parse_detect` 已随 issue #1333 退役删除），消费方直连 `vision.vm.*` 文件路径，零转发层：

- `vm/client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发与拍照（CAPTURE + 等新图），不解析协议
- `vm/task_image.py` — 任务拍照阶段展示的类型与窄观察端口：`TaskImageStage`（业务拍照阶段 kind + label/payload，供 GUI 展示）、`TaskImagePresentationPort`（VisionService 图片阶段上报的窄观察缝）、`image_stage_scope`（阶段上下文）；任务 name 兼作 task_image 会话 kind
- `vm/protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名查 `_PROTOCOLS` 表实例化；`VmProtocolError` 协议层异常
- `capture.py` — 采图接缝：`FrameSource` Protocol、`VmFrameSource` 适配器与 `FRAME_SOURCE_FACTORIES` 显式注册表；采图后端只在组合根装配
- `mvs.py` — `MvsFrameSource`：海康 MVS SDK GigE 相机直连采图；惰性独占打开、断线重连先释放旧会话、软件触发、JPEG 原子落盘、序列号/IP 唯一选机、SDK 阻塞调用线程卸载、探活失败原因落日志（`mvs_probe_failed`）；厂商 Python 封装从外部安装目录加载，不入库；需 MVS SDK ≥ 4.8（4.8.1.2/5.0.0 实测通过；≤3.x 旧封装缺 `MV_CC_GetImageBuffer`/`MV_CC_SaveImageToFileEx2` 且按裸名加载 DLL 在 Python 3.8+ 必失败）
- `backend.py` — 检测后端接缝：`DetectBackend` Protocol（**测试注入缝**）；唯一生产实现 `OpenCVDetectBackend`，组合根不再有检测后端分支
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）；`find_block_detailed`/`find_tray_detailed` 带 `hint_xy`/`exclude_near` 参数，由调用方显式传入建图先验与排除点；抓放目标组装公共方法 `build_pick_target(measurement, *, press_m)` / `build_place_in_slot_target(tray, carried)` / `build_place_on_block_target(support, carried)`（issue #1332 逐实例化：z = 当前实例顶面接触 Z − 下压 / 槽面 + 被放实例自身高度 / 承载实例顶面 + 被放自身高度；press_m 是 config 热更新量故显式传参、服务不持 config；组装数学在模块级纯函数 `assemble_pick_target`/`assemble_place_in_slot_target`/`assemble_place_on_block_target`，测试替身直接复用不复制公式）；同色候选排除/选择算法在模块级纯函数 `select_candidates`（含 20mm 就近排除 + hint 最近选择 + 全排除/多候选分支，测试替身 `FakeCompensationVision` 与生产共用，不复制规则）；OpenCV 特有的证据、多色、就绪检查与台面存档能力封装在实现内部；台面模型（已放置/占用/建图先验/板位姿裁决）归 `agent/workspace.py` 的 `AssemblyWorkspace`，VisionService 不持有任务状态；**观察采图入口（#1333 方案 §4）**：`capture_observation(site, stage, capture_pose, session_id, snapshot_revision)` 唯一采图入口（移动归探索编排层、capture_pose 由调用方从实测位姿读入）→ FrameSource 采图落盘 → `detect_observation(snapshot, site)` 不再采图地跑 `detect_all`（物块点/托盘点均九色，档案绑 waypoint；托盘点全部候选按槽底存档平面解算进 tray_slots，含 `T_CYAN` 式纯块色候选——形态合法但永不匹配六槽基线，归类层按独立方块解释）+ 槽线融合（模块级公开纯函数 `fuse_tray_slots`：颜色候选×槽线候选按 `SLOT_LINE_MATCH_TOLERANCE_PX` 匹配容差内取槽线 direct_line、否则 direct_color，每条槽线至多支持一个候选；匹配候选 `evidence_ids` 追加 `tray_line:<quality>:<evidence>` 标签、`occlusion_evidence` 取三词表证据，未匹配为 None；只透传不否决，block_occluded 归评估层）+ 槽底/台面平面解算 → 不可变 `ObservationSnapshot`（blocks 空 tuple——槽/块分类归 agent 域 assessment，探索层经 dataclasses.replace 填充）
- `models.py` — 数据类簇：VisionObject/BlockObject/TrayObject（绝对坐标、capture_pose，可产出 PickTarget；BlockObject 携带物块实例字段 instance_id/size_mm/top_contact_z_m/height_m/quality，issue #1332——单帧检测的 z 是解算平面高度而非块高）+ 多目契约值对象 `BlockObservationFrame`（一帧顶面中心观测证据）/`HeightQuality`（质量闸指标束，四态 status）/`BlockMeasurement`（逐实例测量结果：顶面接触 Z 主真值、height_m 仅台面基准可靠时派生、动作绑定帧与 require_executable 前置检查）/`BlockFrameDetections`（拍照像素候选 `tuple[ColorCandidate, ...]`，不解算，#1333 强类型）+ 观察契约值对象（#1333）：`ColorCandidate`/`ObservationSite`/`TraySlotObservation`（`occlusion_evidence` 字段 = 检测层线证据三词表 closed/partial_line/line_gap，只描述线本身可信度、仅辅助证据；block_occluded 归 agent 评估层，检测层不产生）/`ObservationSnapshot`/`TaskCardPrecheck`
- `multiview.py` — `MultiViewHeightMeasurement` 多目逐实例高度测量服务（issue #1332 / ADR 0030，#1360 入口改为 canonical instance）：候选观察位状态机（主位粗拍 → 参考锚近似归中精拍 = 默认双目 → 基线/残差不足按有效横向基线最大化换站）；**只测量不拥有身份（#1360）**——入口 `measure_instance(*, instance, waypoint, stations, motion, exclude_near=())`，实例身份由调用方以 canonical `BlockObservation`（或 `CalibrationInstance` 临时校准值对象）传入，模块内无身份生成/更换；`_matches_requested_instance()` 只验证窗口各帧与请求实例一致（颜色/规格/位置）；静止检查（XY 阈值 + 正方形 90° 规范角 wrap90）不通过、身份不确定或物块移动立即返回结构化 `inconsistent`，由调用方触发观察链重观测（不重置换身份继续）；联合三角化消费全部有效帧（禁止帧对平均），残差异常帧剔除重算，基线不足窗口收缩到最新一帧（近共线帧不构成有效约束且会放大亚像素差）；失败计数单物块会话累计（默认上限 3，无 wall-clock 超时兜底），相机采集层异常保留轨迹；证据 JSONL 追加写 `data/evidence/multiview/`（帧/位姿/射线/三角化/异常/重置/结论/耗时，不可覆盖）；`TaskMotionMultiviewAdapter` 把任务/补偿 motion flow 适配到多目运动端口（goto_station/move_centered/station_pose）
- `opencv/backend.py` — OpenCVDetectBackend：组合 `FrameSource` + detector + 全局相机模型 store 不可变快照，像素级检测委托 `DetectionService`；按 plane 语义解算（`None`=逐检测单目估高，`PLANE_SLOT_FLOOR`=槽底存档平面），1° 朝向闸（拍照朝向 vs 标定基准）；槽检测遇平面存档缺省抛 `PlaneNotCalibratedError` 明确业务错误（含空检帧），不静默用错平面；store 一律构造注入（组合根唯一生产实例）；**运行时畸变开关**：构造与 `load_all` 带 `distortion_apply: bool = True`（cli 组合根从 config 捕获注入，仅 .env 重启生效），加载与热更新（reload）经 `effective_camera_model` 走零畸变等效视图（store 层单一实现，见 `../camera/store.py`）；`detect_block_pixels`（issue #1332 多目消费入口：拍照 + 像素候选，不做单目 Z 解算，只执行姿态守卫）；单色 `detect_sync` 与多色 `detect_multi_sync`（一次 imread，issue #1028 复用 detect_all）两个同步检测入口都经 to_thread 跑，不阻塞事件循环；`OpenCVDetectionBatch.detections`/`OpenCVPixelBatch.detections` 与上述同步入口出口均为 `ColorCandidate` 强类型候选（#1333）
- `opencv/detection_service.py` — DetectionService：色块检测统一入口（构造注入 detector + color_profiles），显式 `SearchPolicy` 策略；全部出口（`detect`/`detect_multi`/`find_candidates`）返回 `ColorCandidate` 强类型候选（#1333，dict 出口已退役）；`find_candidates` 供颜色标定页用（REST 边界由 GUI 路由序列化）；多色 `detect_multi` 一次预处理多色共享（issue #1028：detect_all 生产接线，策略语义逐色保持、档案空检出补旁路告警）
- `image_selector.py` — 拍照图片目录最新图选择原语 `latest_capture_image`（唯一实现，issue #1029）：glob `00_*.jpeg`/`00_*.jpg` 按文件名倒序取最新，无图返回 None；VmClient（无图 → `""` 轮询中间态）与 OpenCVDetectBackend（无图 → FileNotFoundError 终止态）两处 `_latest_image` 均为其一行语义包装，VM 命名规则变化只改本文件
- `opencv/detector.py` — ColorDetector：HSV 颜色块检测管线（6 色同逻辑，仅阈值不同，默认阈值 `DEFAULT_THRESHOLDS`）；`detect`/`detect_all` 出口为 `ColorCandidate` 强类型候选（#1333，无 dict 双轨），quality 由 `_square_quality` 从正方形门裕度派生（矩形度/长宽比两 margin 均值，`_square_metrics` 与 `is_square_block` 共用同一组指标，面积规格一致性不进 detector）；`detect_all(img, colors, profiles)` 一次预处理多色共享，与逐色 `detect` 逐位等价
- `opencv/tray_lines.py` — TrayLineDetector：托盘黑框线检测（issue #1333 方案 §5 + grilling 3/7 决议 3），颜色候选邻域内拟合同心黑框（自适应阈值→挖除色块→Hough 线段→正交两组方向聚类→平行线拟合→锚点层配对→两组层中线交点=槽中心），输出 `SlotLineCandidate`（center_px/angle_deg/line_quality/layer_count/spacing_px/occlusion_evidence）辅助证据；**线证据三词表**：模块级公开常量 `OCCLUSION_EVIDENCE_VOCABULARY`（closed/partial_line/line_gap，旧 `*_edge_partial` 词表已退役，产出恒在词表内）——只描述线本身可信度，block_occluded（被方块遮挡）检测层禁用、归 agent 评估层；**参数注入缝**：`TrayLineDetector.__init__(**overrides)` + 公开白名单 `OVERRIDABLE_PARAMS`（新增可调参数须显式登记，未知键抛 TypeError，默认构造行为不变）；纯像素域（无相机模型/无 I/O/无刚体拟合，mm 换算归上层消费 spacing_px），缺口只降质量不否决；所有常量是未校准管线参数（#1333 黑框线评估纪律，生产闸值待 #1351 实测），输出不得单独判定槽位占用
- `opencv/lighting.py` — 光照自适应预处理：`boost_saturation_if_washed`（洗白场景 S 通道 ×5 增强）与 `BOOSTED_CLOSE_KERNEL`（增强时换大闭运算核）；只作用于默认阈值路径，颜色档案采样/检测仍在原图域
- `opencv/homography.py` — HomographyModel：纯数学模型，只负责单应性求解、像素 → 世界坐标与角度变换；不持有层身份、工作高度、文件存储或热更新生命周期；角度规范化复用 `robot_protocol.placement_math.canonical_angle_from_corners` 共享原语（2 方向 4θ 合并，`min_resultant=None` 关闭守卫）
- ~~`opencv/touch_estimate.py`~~ — 已随 issue #1332 单目链退役删除（平面标定改直触基准，块高度走多目）
- `../camera/model.py` — GlobalCameraModel 全局相机模型：固定朝向下单应结构列（h3 = h3_ref + t·w − Δx·h1 − Δy·h2，对相机平移与目标面接触高度严格线性，针孔+去畸变下精确）；多档扫点结构化 DLT（12 未知量跨档共享）+ Nelder-Mead 畸变自标定（k1,k2,p1,p2；焦距标称、主点画面中心）；`transform`/`transform_points`/`world_to_pixel`/`transform_angle` 与多目射线数学（issue #1332：`projection_matrix_for_contact`/`pixel_ray_for_contact`/`reproject_contact_point`/`triangulate_rays`，单目估高已退役删除）；`calibrate` 是唯一求解入口。vision 与 calibration 双向消费的公共下游，详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../camera/store.py` — CameraModelStore：全局相机模型单文件持久化（`runtime_config/calibration/camera_model.json` = 模型 + 平面存档 PlaneArchives(槽底/台面接触高度) + revision 指纹），「写入即通知」订阅广播（单订阅者异常不阻断），订阅者（vision 热更新/placement_correction 刷新/placement_compensation 刷新/杯偏心刷新）全部在 cli 组合根注册，详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../calibration/placement/correction.py` — 放置校正持久化：默认根 `runtime_config/calibration/`，样本、会话标记（session.json）和证据（evidence/）位于 `placement_correction/`
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `runtime_config/calibration/colors/{waypoint}.json`；`COLORS_CONFIG_ITEM` 现场配置项描述符（colors 目录补建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配）

## 关键约定

- **采图后端注入**：`config.vision_capture_backend`（`"vm" | "mvs"`，.env 用 `VISION_CAPTURE_BACKEND`）在 `cli.py` 组合根经 `create_frame_source()` 注册表装配，默认 `vm`。`OpenCVDetectBackend` 只依赖 `FrameSource`，不依赖 `VmClient`。不自动降级；失败明确上浮，由操作员改配置并重启切换。
- **有效组合**：检测后端唯一 = OpenCV（`vision_backend` 配置已随 #1333 删除，旧 .env 残留行被 BaseSettings 忽略）；采图 `vm`（VM CAPTURE）或 `mvs`（SDK 直连）二选一。VM 采图客户端存在时选 `mvs` 在装配期拒绝（"VM 采图与 MVS SDK 互斥"，避免两个程序争抢相机）。
- **MVS 设备选择**：优先按 `mvs_camera_serial`，也可按 `mvs_camera_ip`；两者同时配置时必须匹配同一台。均为空时仅接受恰好一台 GigE 相机，多台或零台明确报错。`mvs_python_path` 为空时从 `MVCAM_COMMON_RUNENV/Samples/Python/MvImport` 推导。
- **后端注入**：检测后端在 `src/embodied_agent/cli.py` 组合根唯一构造 `OpenCVDetectBackend.load_all(store, ...)`（与组合根共享同一 CameraModelStore 实例）；无检测后端配置项，`DetectBackend` Protocol 只作测试注入缝。
- **后端能力封装**：`DetectBackend` 是检测接缝（测试注入缝；生产恒 OpenCV）。带证据检测、同帧多色检测、标定就绪检查与放置高度解析只在 VisionService 实现内部经 concrete OpenCV adapter 完成，调用方只使用 VisionService 的高阶接口；注入非 OpenCV 后端缝时调用带证据接口明确报错。`VisionService.color_calibration_available()` 按当前实际接线判断本地颜色标定能力。
- **装配位置先验颜色门**：`VisionService.position_prior_colors(required_colors)` 返回可建立装配位置先验的颜色——只采纳已有本地颜色档案的颜色（VM 内部经验分支已随 #1333 退役）。该接口只约束先验采样，正式检测策略不变。
- **OpenCV 检测策略（显式化）**：`DetectionService.SearchPolicy` 定义三条策略，调用方必须显式选择，禁止静默退化。
  - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用。有档案且档案路径检出为空时，用默认阈值做一次旁路试检；旁路命中则记 warning「颜色档案疑似过期，请重新标定」（action=`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义。
  - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
  - `DEFAULT_ONLY`：仅默认阈值——保留为 `DetectionService` 公开策略（VM 模式九点标定消费方已随 #1333 退役，现无生产调用方）。
- **单例接线**：`cli.py` 组合根创建 `DetectionService` 全局单例，注入 `OpenCVDetectBackend.load_all()` 与 `create_router()`；`ColorProfileStore` 随该单例全局共享，标定页写盘与 OpenCV 后端/GUI 路由检测缓存一致。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角，且为 mod 90 折叠后的规范角 `[-45°, 45°)`。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
- **链路角色**：VM = TCP 服务端，PC = 客户端（PC 主动连出），CRLF 一问一答 ASCII；端口 = `config.vision_port`（默认 8000，.env 可配）。
- **全局相机模型与平面语义**：
  - 解算内核：固定朝向下 h1/h2 列不变、h3 列对「相机平移 + 目标面接触高度」严格线性（针孔+去畸变下精确非近似）——任意高度/任意站位（同姿态纯 XY 平移）拍照都按「拍照位姿 − 标定基准位姿」精确修正。
  - 检测平面语义（issue #1332）：方块类检测（含 plane=None 缺省）用**台面存档平面**（`PLANE_TABLE`）解算 XY——z 是解算平面高度而非块高（块高一律由多目测量给出）；已放块/落槽复检显式 `PLANE_SLOT_FLOOR`（更接近真实顶面，透视偏移最小）；平面未标定抛 `PlaneNotCalibratedError`；抓取下降以 `grip_press_m` 下压量过当前实例顶面接触 Z（该量为吸盘弹簧安全余量，GUI 设置页可调）。
  - 链路签名：`DetectBackend.detect(..., plane=None)` 携带平面语义（测试注入缝；生产恒 OpenCV），`OpenCVDetectBackend.detect_with_evidence(..., plane=None)` 在 VisionService 内部用同一语义。`detect_trays` / `find_tray` / `find_tray_detailed` 走 `PLANE_SLOT_FLOOR`；块检测走逐检测估高。`CalibrationNotReadyError(reason)` 单参。
  - 存档缺省语义：模型已发布但平面存档未标定（模块 1 完成、模块 2 未做）的窗口期，`PLANE_SLOT_FLOOR` 槽检测遇 `plane_archives=None` 抛 `PlaneNotCalibratedError`（「平面未标定，请先完成平面标定」，含空检帧，GUI 可见），不静默用错平面；`plane=None` 逐检测估高路径不受影响。GUI 标定页经 `GET /api/calibration/homography/status` 的 `plane_calibrated` 展示平面标定状态。
  - `TrayObject.z` 语义：槽面接触高度（存档平面；槽位印刷与盘面同平面，槽无深度）。抓放目标组装单点（issue #637 → #1332 逐实例化）：`build_pick_target(measurement, *, press_m)` z = 当前实例顶面接触 Z − 下压；`build_place_in_slot_target(tray, carried)` z = 槽面 + 被放实例自身高度；`build_place_on_block_target(support, carried)` z = 承载实例顶面 + 被放自身高度（承载面须当前重新观测）；质量闸未过或高度缺失直接结构化失败（`block_height_m` 全局块高已退役）。`table_plane_touch_z()` / `slot_floor_touch_z()` 提供存档读取。`capture_block_frame` 是多目消费的像素候选入口（OpenCV 后端专用，不做单目 Z 解算）。
  - 守卫：拍照朝向与标定基准差 >1° 拒绝解算（`ObservationPoseMismatchError`）；不设拍照高度上限闸。
- **协议扩展方式**：新增 `VmProtocolVn` 策略类并注册进 `vm/protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- VM 颜色检测已退役（#1333）：`vm/` 只承载采图（CAPTURE/PING/图片轮询/拍照回执/连接生命周期）；`VmFrameSource` 把该能力适配到 `FrameSource`，检测一律走 OpenCV。
- **畸变与精度**：多档扫点含畸变自标定（Nelder-Mead 只解 k1,k2,p1,p2，焦距取标称、主点取画面中心），解算先去畸变再进模型；面积口径（掩码像素面积）把方块侧面色带导致的边界偏差降为对面积的二阶小量；抓取链路 `grip_press_m` 下压量即吸盘弹簧安全余量（GUI 设置页可调），以真机验收实测为准。
- 组合根直接构造 `OpenCVDetectBackend`（`DetectBackend` Protocol 保留为测试注入缝）；业务调用方面向 VisionService 高阶接口，不下转到具体后端类；concrete OpenCV adapter 的能力判断只留在 VisionService 实现内部。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
