# vision/ — 视觉模块

一句话定位：VisionMaster（VM）TCP 检测 + OpenCV 自建检测双后端，统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

顶层为门面与契约层（#720 目录归位：VisionMaster 协议族归 `vm/` 子包，消费方直连 `vision.vm.*` 文件路径，零转发层）：

- `vm/client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发，不解析协议（原顶层 `vm_client.py`，#720 归位）
- `vm/adapter.py` — VmDetectAdapter：VM 检测结果（相机系 mm）内联解算为基坐标（米）——拍照位姿 + 偏移(mm→m) + 相机→吸盘平移，Z 取 `work_z`（issue #424：transform 包退役内联）；忽略 waypoint/plane（原顶层 `vm_adapter.py`，#720 归位）
- `vm/task_image.py` — 任务拍照阶段展示的类型与窄观察端口：`TaskImageStage`（业务拍照阶段 kind + label/payload，供 GUI 展示）、`TaskImagePresentationPort`（VisionService 图片阶段上报的窄观察缝）、`image_stage_scope`（阶段上下文）；任务 name 兼作 task_image 会话 kind（原顶层 `task_image.py`，#720 归位）
- `vm/protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名实例化；`VmProtocolError` 协议层异常（原顶层 `protocol.py`，#931 归位）
- `backend.py` — 检测后端接缝：只保留 `DetectBackend` Protocol，由 `VmDetectAdapter` 与 `OpenCVDetectBackend` 两个真实 adapter 实现
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）；`find_block_detailed`/`find_tray_detailed` 新增 `hint_xy`/`exclude_near` 参数，由调用方显式传入建图先验与排除点；抓放目标高度组装公共方法 `build_pick_target(block, *, press_m)` / `build_place_target(tray)` / `block_top_touch_z()`（issue #637 单点：z = 台面触摸 + 块高 − 下压 / 槽底 + 块高 / 台面触摸 + 块高，VM/未标定/press_m None 分支收在服务内部，调用方零取数；press_m 是 config 热更新量故显式传参、服务不持 config；组装数学在模块级纯函数 `assemble_pick_target`/`assemble_place_target`/`assemble_block_top_touch_z`，测试替身直接复用不复制公式）；OpenCV 特有的证据、多色、就绪检查与台面存档能力封装在 VisionService 实现内部；`confirm_placed` 已引入空检出双帧确认（首帧空则重拍复核，两帧皆空才判成功，issue #193）；台面模型（已放置/占用/建图先验/板位姿裁决）归 `agent/workspace.py` 的 `AssemblyWorkspace` 统一拥有，VisionService 不持有任务状态（issue #311）
- `models.py` — VisionObject/BlockObject/TrayObject 数据类（携带绝对坐标、capture_pose，可产出 PickTarget）
- `opencv/backend.py` — OpenCVDetectBackend：组合 detector + 全局相机模型 store 不可变快照，像素级检测委托 `DetectionService`；按 plane 语义解算（#590：`None`=逐检测单目估高，`PLANE_SLOT_FLOOR`=槽底存档平面），1° 朝向闸（拍照朝向 vs 标定基准），ΔZ 高度闸已删除（模型按拍照位姿精确修正）；槽检测（`PLANE_SLOT_FLOOR`）遇平面存档缺省（模块 1 已发布、模块 2 未标定，#649）抛 `PlaneNotCalibratedError` 明确业务错误（含空检帧），不静默用错平面；store 一律构造注入（实例归一，组合根唯一生产实例，issue #401）。**运行时畸变开关（issue #670 期 1）**：构造与 `load_all` 增 `distortion_apply: bool = True`（cli 组装根从 config 捕获注入，仅 .env 重启生效），加载与热更新（reload）经 `effective_camera_model` 走零畸变等效视图（store 层单一实现，见 `../camera/store.py`，issue #717 迁出）
- `opencv/detection_service.py` — `DetectionService`：色块检测统一入口（构造注入 detector + color_profiles），显式 `SearchPolicy` 策略；`find_candidates` 供颜色标定页用
- `opencv/detector.py` — HSV 颜色块检测管线（6 色同逻辑，仅阈值不同）；`detect_all(img, colors, profiles)` 一次预处理多色共享（issue #357），与逐色 `detect` 逐位等价，`detect` 原签名原语义保留
- `opencv/lighting.py` — 光照自适应预处理：`boost_saturation_if_washed`（洗白场景 S 通道 ×5 增强，issue #141）与 `BOOSTED_CLOSE_KERNEL`（增强时换大闭运算核）；只作用于默认阈值路径，颜色档案采样/检测仍在原图域
- `opencv/homography.py` — HomographyModel：纯数学模型，只负责单应性求解、像素 → 世界坐标与角度变换；不持有层身份、工作高度、文件存储或热更新生命周期；mod-90 折叠与 4θ 圆平均复用 `robot_protocol.placement_math` 共享原语（仅 2 个方向估计、无冗余度，显式关闭守卫 `min_resultant=None`，issue #386）
- `opencv/touch_estimate.py` — 逐检测面积口径估平面接触 z（`estimate_touch_zs`，#639：掩码像素面积 + 质心二分反解；估高越界返回 None 跳过该检测不中止整帧）：`GlobalCameraModel.estimate_plane_touch_z` 的逐检测批处理包装，原属 `calibration/capture_utils.py`（issue #717 迁入——估高随解算消费方归属 vision）；OpenCV 后端解算与平面标定会话（calibration→vision 单向合法）共用此单点实现
- `../camera/model.py` — GlobalCameraModel 全局相机模型（#590）：固定朝向下单应结构列（h1/h2 不变，h3 = h3_ref + t·w − Δx·h1 − Δy·h2 对相机平移与目标面高度严格线性，针孔+去畸变下精确）；多档扫点结构化 DLT（12 未知量跨档共享）+ Nelder-Mead 畸变自标定（k1,k2,p1,p2；焦距标称、主点画面中心）；`transform/transform_points/world_to_pixel/transform_angle` 与单目估高 `estimate_plane_touch_z(area_px, center_px, *, capture_pose, size_mm)`（面积口径 #639）；`calibrate` 是唯一求解入口。原属 `vision/opencv/camera_model.py`，issue #717 独立成 `embodied_agent/camera` 模块（vision 与 calibration 双向消费的公共下游），详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../camera/store.py` — CameraModelStore：全局相机模型单文件持久化（`runtime_config/calibration/camera_model.json` = 模型 + 平面存档 PlaneArchives(槽底/台面接触高度) + revision 指纹），「写入即通知」订阅机制（issue #401 同款：多订阅者广播，单订阅者异常不阻断），订阅（vision 热更新/placement_correction 刷新/placement_compensation 刷新/migration）全部在 cli 组合根注册。原属 `../calibration/camera_model_store.py`，issue #717 迁入 `embodied_agent/camera`（消除 vision→calibration 同层交叉），详见 [`camera/AGENTS.md`](../camera/AGENTS.md)
- `../calibration/placement/correction.py` — 放置校正持久化：默认根为 `runtime_config/calibration/`，样本、会话标记和证据位于 `placement_correction/`
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `runtime_config/calibration/colors/{waypoint}.json`；`COLORS_CONFIG_ITEM` 现场配置项描述符（#813：colors 目录补建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配）

## 关键约定

- **后端注入**：`config.vision_backend`（"vm" | "opencv"，定义于 `src/embodied_agent/config.py`，.env 用 `VISION_BACKEND`）在 `src/embodied_agent/cli.py` 组合根处切换——opencv 走 `OpenCVDetectBackend.load_all(store, ...)`（与组合根共享同一 CameraModelStore 实例，issue #401），vm 走 `VmDetectAdapter(vm_client, config)`（解算算术内联于适配器，issue #424）。
- **后端能力封装**：`DetectBackend` 是两个真实 adapter 共用的唯一检测接缝。原单 adapter 的 `EvidenceBackend` 与 `VisionService.evidence_backend` 已删除；VisionService 在实现内部使用 concrete OpenCV adapter 完成带证据检测、同帧多色检测、标定就绪检查与放置高度解析，调用方只使用 VisionService 的高阶接口。`VisionService.color_calibration_available()` 按当前实际接线判断本地颜色标定能力。
- **装配位置先验颜色门**：`VisionService.position_prior_colors(required_colors)` 返回可建立装配位置先验的颜色。OpenCV 仅返回已有本地颜色档案的颜色；VM 无法由 PC 检查其内部颜色经验，视 VisionMaster 内部标定有效并保留全部请求颜色。该接口只约束先验采样，正式检测策略不变。
- **OpenCV 检测策略（显式化）**：`DetectionService.SearchPolicy` 定义三条策略，调用方必须显式选择，禁止静默退化。
  - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用。有档案且档案路径检出为空时，会用默认阈值做一次旁路试检；若旁路命中则记 warning「颜色档案疑似过期，请重新标定」（action=`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义（issue #193）。
  - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
  - `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**保持旧行为。
- **单例接线**：`cli.py` 组合根创建 `DetectionService` 全局单例，注入 `OpenCVDetectBackend.load_all()` 与 `create_router()`；`ColorProfileStore` 随该单例全局共享，标定页写盘与 OpenCV 后端/GUI 路由检测缓存天然一致（issue #94）。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角，且为 mod 90 折叠后的规范角 `[-45°, 45°)`（issue #261）。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
- **链路角色**：VM = TCP 服务端，PC = 客户端（PC 主动连出），CRLF 一问一答 ASCII；端口 = `config.vision_port`（默认 8000，.env 可配）
> **机制演进（#590，2026-08-20）**：多高度按用途分层（tray_floor / tray_block_top / 源区平铺层 + 默认层指针）整体退役，由**一个全局相机模型 + 两个平面存档数（槽底/台面接触高度）**替代。旧「同一观察位多层多用途」小节的层作用域/默认层/跨用途回退机制全部不存在了；旧层按指纹纪律诚实清零（不做折算迁移）。下文按 #590 重写。

- **全局相机模型与平面语义（#590）**：
  - 解算内核：固定朝向下 h1/h2 列不变、h3 列对「相机平移 + 目标面接触高度」严格线性（针孔+去畸变下精确非近似）——任意高度/任意站位（同姿态纯 XY 平移）拍照都按「拍照位姿 − 标定基准位姿」精确修正，旧观察位 XY 补偿机制被统一吸收。
  - 逐检测 Z：方块/已放块的检测输出 (XY, Z, 角度) 三元组，Z 由 30mm 顶面面积先验当帧单目估出（面积口径 #639）；槽色块检测用存档槽底平面（`PLANE_SLOT_FLOOR`），XY 精度稳定不随帧抖；抓取下降以 `grip_press_m` 下压量过检测 Z，该量语义为吸盘弹簧安全余量（GUI 设置页可调）。
  - 链路签名：`DetectBackend.detect(..., plane=None)` 携带平面语义，`VmDetectAdapter` 忽略该参数（VM 无模型概念，Z 取 work_z 不变），`OpenCVDetectBackend` 的 concrete `detect_with_evidence(..., plane=None)` 在 VisionService 内部使用同一语义。`detect_trays` / `find_tray` / `find_tray_detailed` / `confirm_placed` 走 `PLANE_SLOT_FLOOR`；块检测走逐检测估高。`CalibrationNotReadyError(reason)` 单参。
  - 存档缺省语义（#649）：模型已发布但平面存档未标定（模块 1 完成、模块 2 未做）的窗口期，`PLANE_SLOT_FLOOR` 槽检测遇 `plane_archives=None` 抛 `PlaneNotCalibratedError`（明确业务错误「平面未标定，请先完成平面标定」，含空检帧，GUI 可见），不静默用错平面；`plane=None` 逐检测估高路径不受影响。GUI 标定页模型状态经 `GET /api/calibration/homography/status` 的 `plane_calibrated` 展示平面标定状态。
  - `TrayObject.z` 语义：盘面接触高度（存档平面；槽位印刷与盘面同平面，槽无深度）；放置 z = z + 块高（全触摸链：anchor 块顶触摸 − 盘面触摸，issue #660/#661），由 `VisionService.build_pick_target` / `build_place_target` 单点计算（issue #637：装配步/补偿学习/放置校正教学共用，调用方零取数）。`VisionService.table_plane_touch_z()` 提供台面存档读取，`VisionService.block_height_m()` 提供块高读取（运行期唯一读取点，未标定/VM 返回 None）；`block_top_touch_z()` 提供块顶接触高度（台面触摸 + 块高，归中双拍平面口径，issue #673）。
  - 守卫：拍照朝向与标定基准差 >1° 拒绝解算（`ObservationPoseMismatchError`，ADR 0014 延续）；旧「拍照高度差 5mm 拒绝」闸已删除；不设拍照高度上限闸。
- **协议扩展方式**：视觉侧改协议（如规划中的 V3：请求携带机器人位姿 x,y,r、VM 直接返回世界坐标）时，新增 `VmProtocolV3` 策略类并注册进 `vm/protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- `calibration_data/` 仅是统一现场配置根首次创建时的旧标定迁移源；迁移已收口至 `runtime_config/calibration/`，旧目录已清理。新根存在后只使用 `runtime_config/calibration/`，不回退读取旧目录。
- VM 无全局模型/图像证据概念：VmDetectAdapter 的 reload/remove 是无参空实现；VisionService 在 VM 模式保持基础检测与逐色多次检测旧路径，调用 OpenCV 专属的带证据接口时明确报错。
- **畸变与精度（#590 自标定）**：多档扫点含畸变自标定（Nelder-Mead 只解 k1,k2,p1,p2，焦距取标称、主点取画面中心），解算先去畸变再进模型；#142 时代的「不纠畸变」结论已被取代，但「工作包络内畸变低于噪声底」的实测仍支持自标定的初值质量。仿真实测：面积口径（#639）以掩码像素面积替代边长口径，把方块侧面色带导致的边界偏差从对边长的一阶污染降为对面积的二阶小量（旧边长口径系统性偏高 ~8.5mm）；抓取链路 `grip_press_m` 下压量转为吸盘弹簧安全余量（GUI 设置页可调），真机验收实测后调。
- 组合根通过 `DetectBackend` Protocol 注入后端；业务调用方面向 VisionService 高阶接口，不下转到具体后端类。concrete OpenCV adapter 的能力判断只留在 VisionService 实现内部。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
