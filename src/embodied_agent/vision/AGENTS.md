# vision/ — 视觉模块

一句话定位：VisionMaster（VM）TCP 检测 + OpenCV 自建检测双后端，统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

- `vm_client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发，不解析协议
- `protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名实例化
- `vm_adapter.py` — VmDetectAdapter：VM 检测结果（相机系 mm）内联解算为基坐标（米）——拍照位姿 + 偏移(mm→m) + 相机→吸盘平移，Z 取 `work_z`（issue #424：transform 包退役内联）；忽略 waypoint/layer
- `backend.py` — 检测后端接缝：只保留 `DetectBackend` Protocol，由 `VmDetectAdapter` 与 `OpenCVDetectBackend` 两个真实 adapter 实现
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）；`find_block_detailed`/`find_tray_detailed` 新增 `hint_xy`/`exclude_near` 参数，由调用方显式传入建图先验与排除点；OpenCV 特有的证据、多色、就绪检查与放置高度能力封装在 VisionService 实现内部；`confirm_placed` 已引入空检出双帧确认（首帧空则重拍复核，两帧皆空才判成功，issue #193）；`detect_blocks_multi` 新增 `purpose` 可选透传（目标区槽内块观测传块顶层用途，issue #331）；台面模型（已放置/占用/建图先验/板位姿裁决）归 `agent/workspace.py` 的 `AssemblyWorkspace` 统一拥有，VisionService 不持有任务状态（issue #311）
- `models.py` — VisionObject/BlockObject/TrayObject 数据类（携带绝对坐标、capture_pose，可产出 PickTarget）
- `task_image.py` — 任务拍照阶段展示的类型与窄观察端口：`TaskImageStage`（业务拍照阶段 kind + label/payload，供 GUI 展示）、`TaskImagePresentationPort`（VisionService 图片阶段上报的窄观察缝）、`image_stage_scope`（阶段上下文）；任务 name 兼作 task_image 会话 kind
- `colors.py` — 颜色映射：中文（AI 输出/播报，兼容“红”/“红色”等六色别名）↔ 英文大写（VM 命令）
- `opencv/backend.py` — OpenCVDetectBackend：组合 detector + 标定层目录不可变快照，像素级检测委托 `DetectionService`；按观测点/用途/层解析，支持标定热更新；标定层目录一律构造注入（实例归一，组合根唯一生产实例，issue #401）
- `opencv/detection_service.py` — `DetectionService`：色块检测统一入口（构造注入 detector + color_profiles），显式 `SearchPolicy` 策略；`find_candidates` 供颜色标定页用
- `opencv/detector.py` — HSV 颜色块检测管线（6 色同逻辑，仅阈值不同）；`detect_all(img, colors, profiles)` 一次预处理多色共享（issue #357），与逐色 `detect` 逐位等价，`detect` 原签名原语义保留
- `opencv/lighting.py` — 光照自适应预处理：`boost_saturation_if_washed`（洗白场景 S 通道 ×5 增强，issue #141）与 `BOOSTED_CLOSE_KERNEL`（增强时换大闭运算核）；只作用于默认阈值路径，颜色档案采样/检测仍在原图域
- `opencv/homography.py` — HomographyModel：纯数学模型，只负责单应性求解、像素 → 世界坐标与角度变换；不持有层身份、工作高度、文件存储或热更新生命周期；mod-90 折叠与 4θ 圆平均复用 `robot/placement_math.py` 共享原语（仅 2 个方向估计、无冗余度，显式关闭守卫 `min_resultant=None`，issue #386）
- `../calibration/homography_catalog.py` — HomographyCatalog：管理 `runtime_config/calibration/homography/` 下的标定层，统一拥有层作用域、默认选择、JSON 持久化与写后热更新通知（订阅者列表广播，订阅注册集中在 cli 组合根，issue #401）；对消费者提供不可变聚合视图
- `../calibration/placement.py` — 放置校正持久化：默认根为 `runtime_config/calibration/`，样本、会话标记和证据位于 `placement_correction/`
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `runtime_config/calibration/colors/{waypoint}.json`

## 关键约定

- **后端注入**：`config.vision_backend`（"vm" | "opencv"，定义于 `src/embodied_agent/config.py`，.env 用 `VISION_BACKEND`）在 `src/embodied_agent/cli.py` 组合根处切换——opencv 走 `OpenCVDetectBackend.load_all(catalog, ...)`（与组合根共享同一 HomographyCatalog 实例，issue #401），vm 走 `VmDetectAdapter(vm_client, config)`（解算算术内联于适配器，issue #424）。
- **后端能力封装**：`DetectBackend` 是两个真实 adapter 共用的唯一检测接缝。原单 adapter 的 `EvidenceBackend` 与 `VisionService.evidence_backend` 已删除；VisionService 在实现内部使用 concrete OpenCV adapter 完成带证据检测、同帧多色检测、标定就绪检查与放置高度解析，调用方只使用 VisionService 的高阶接口。`VisionService.color_calibration_available()` 按当前实际接线判断本地颜色标定能力。
- **装配位置先验颜色门**：`VisionService.position_prior_colors(required_colors)` 返回可建立装配位置先验的颜色。OpenCV 仅返回已有本地颜色档案的颜色；VM 无法由 PC 检查其内部颜色经验，视 VisionMaster 内部标定有效并保留全部请求颜色。该接口只约束先验采样，正式检测策略不变。
- **OpenCV 检测策略（显式化）**：`DetectionService.SearchPolicy` 定义三条策略，调用方必须显式选择，禁止静默退化。
  - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用。有档案且档案路径检出为空时，会用默认阈值做一次旁路试检；若旁路命中则记 warning「颜色档案疑似过期，请重新标定」（action=`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义（issue #193）。
  - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
  - `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**保持旧行为。
- **单例接线**：`cli.py` 组合根创建 `DetectionService` 全局单例，注入 `OpenCVDetectBackend.load_all()` 与 `create_router()`；`ColorProfileStore` 随该单例全局共享，标定页写盘与 OpenCV 后端/GUI 路由检测缓存天然一致（issue #94）。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角，且为 mod 90 折叠后的规范角 `[-45°, 45°)`（issue #261）。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
> **实现演进说明（issue #159，2026-08-01）**：#132 的 `_meta.json` 用途指针已被**用途文件夹隔离存储**取代。`tray_floor` / `tray_block_top` 不再是指向某层的不可见指针，而是 `{waypoint}/{purpose}/` 子文件夹；物理含义与存储位置完全对应，杜绝"多个目标共享同一参数"的黑户层。缺层不再回退默认层，避免 #125 同类撞机风险。下段已按 #159 重写。

- **多层标定与层用途（issue #159）**：同一观察位可在不同高度各建一层，有用途观察位按用途分子文件夹存储，运行时按（用途, 层）取模型。
  - 机制基石：扫点时标记物全程静止、相机纯平移，世界坐标由机械臂恒等式 `world = F + (P_obs − Pᵢ)` 合成，因此任意高度平面都可用同一流程建层（色卡平放槽底 = 托盘底板层；物块放槽里 = 槽内物块层）。
  - 用途枚举与物理含义：`tray_floor`（托盘底板层，槽底，即物块下表面）与 `tray_block_top`（槽内物块层，物块上表面）。`PURPOSE_LABELS` 提供中文标签，`PURPOSE_WAYPOINTS = {"target_area_obs"}` 定义在 `calibration/homography_catalog.py`。
  - 存储契约：根目录为 `runtime_config/calibration/homography/`。无用途观察位平铺 `{waypoint}/{layer}.json`；有用途观察位按 `{waypoint}/{purpose}/{layer}.json` 隔离；`_meta.json` 的 `purpose_layers` 指针字段已退役。平铺作用域用 `default_layer` 标记默认层，用途作用域用 `purpose_defaults: {purpose: layer}` 标记默认层。有用途观察位目录下的平铺旧文件一律无视（不扫描/不列举/不加载）。
  - 层管理接口：调用方只通过 `HomographyCatalog.inspect/inventory/publish/choose_default/discard_layer/discard_waypoint` 管理生命周期；`HomographyModel` 不提供存储兼容包装。删空用途文件夹时目录同步移除。
  - 消费点：`find_tray` / `detect_trays` / `confirm_placed` / `find_tray_detailed` 缺省时按 `tray_floor` 取层解算托盘 XY；`place_anchor_z()` 提供 `tray_block_top` 文件夹默认层的 `anchor_z`，由 `VisionService._wrap_tray` 覆写为 `TrayObject.z`（放置工作高度）。
  - 零跨用途回退（issue #159）：`OpenCVDetectBackend.place_anchor_z` 不再回退默认层，缺槽内物块层返回 `None`；`VisionService._wrap_tray` 在 `place_anchor_z` 为 `None` 时抛 `CalibrationNotReadyError`（`purpose=PURPOSE_TRAY_BLOCK_TOP`）。显式传层的调试/校核路径不做 z 覆写。
  - 链路签名：`DetectBackend.detect(..., purpose=None)` 携带用途文件夹作用域，`VmDetectAdapter` 忽略该参数（VM 无层概念），`OpenCVDetectBackend` 的 concrete `detect_with_evidence(..., purpose=None)` 在 VisionService 内部使用同一语义。`detect_trays` / `find_tray` / `find_tray_detailed` / `confirm_placed` 同样接受 `purpose`；业务路径缺省为 `tray_floor`，显式传层的调试/校核路径不强制用途。`CalibrationNotReadyError` 带 `purpose` 字段，错误消息含用途标签。
  - `TrayObject.z` 语义：托盘 XY 在底板层解算，但 z 是放置工作高度（槽内物块层文件夹默认层的 `anchor_z`）；显式传层的调试/校核路径不做 z 覆写。
- **协议扩展方式**：视觉侧改协议（如规划中的 V3：请求携带机器人位姿 x,y,r、VM 直接返回世界坐标）时，新增 `VmProtocolV3` 策略类并注册进 `protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- `calibration_data/` 仅是统一现场配置根首次创建时的旧标定迁移源；迁移已收口至 `runtime_config/calibration/`，旧目录已清理。新根存在后只使用 `runtime_config/calibration/`，不回退读取旧目录。
- VM 无标定层/图像证据概念：VmDetectAdapter 的 reload/remove 是空实现；VisionService 在 VM 模式保持基础检测与逐色多次检测旧路径，调用 OpenCV 专属的带证据接口时明确报错。
- **畸变与精度（issue #142）**：当前链路不纠畸变；真机实测表明，在工作包络 r≤980px 范围内镜头畸变低于噪声底——标定残差 0.1px 级平坦、边缘 30mm 物块边长 29.5~30.2mm 无半径趋势、静态物边缘重复测量 σ=0.04mm。超出该半径范围未测。量化评论与原始数据见 GitHub issue #142 评论：https://github.com/lscatfish/Embodied-Intelligence/issues/142#issuecomment-5146220499。issue 保持 open 半关闭；重开条件：业务进入 r>1000px / #132 修完复验仍超差 / 换相机镜头。
- 组合根通过 `DetectBackend` Protocol 注入后端；业务调用方面向 VisionService 高阶接口，不下转到具体后端类。concrete OpenCV adapter 的能力判断只留在 VisionService 实现内部。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
