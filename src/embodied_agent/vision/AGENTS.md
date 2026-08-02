# vision/ — 视觉模块

一句话定位：VisionMaster（VM）TCP 检测 + OpenCV 自建检测双后端，统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

- `vm_client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发，不解析协议
- `protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名实例化
- `vm_adapter.py` — VmDetectAdapter：VM 检测结果（相机系 mm）经 CoordinateTransform 解算为基坐标（米）；忽略 waypoint/layer
- `backend.py` — 检测后端接缝：DetectBackend Protocol（两后端都实现）+ EvidenceBackend Protocol（仅 OpenCV 实现，富证据能力）
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）+ WorldState（已放置状态/建图缓存，唯一事实来源）；`confirm_placed` 已引入空检出双帧确认（首帧空则重拍复核，两帧皆空才判成功，issue #193）
- `models.py` — VisionObject/BlockObject/TrayObject 数据类（携带绝对坐标、capture_pose，可产出 PickTarget）
- `colors.py` — 颜色映射：中文（AI 输出/播报，兼容“红”/“红色”等六色别名）↔ 英文大写（VM 命令）
- `opencv/backend.py` — OpenCVDetectBackend：组合 detector + homography，像素级检测委托 `DetectionService`；多层标定（"waypoint@layer"）+ 用途层解析（`tray_floor` / `tray_block_top`），支持标定热更新
- `opencv/detection_service.py` — `DetectionService`：色块检测统一入口（构造注入 detector + color_profiles），显式 `SearchPolicy` 策略；`find_candidates` 供颜色标定页用
- `opencv/detector.py` — HSV 颜色块检测管线（6 色同逻辑，仅阈值不同）
- `opencv/homography.py` — HomographyModel：像素 → 世界坐标映射；标定存 `data/calibration/homography/{waypoint}/{layer}.json`（无用途观察位平铺）或 `{waypoint}/{purpose}/{layer}.json`（有用途观察位按用途分子文件夹），`_meta.json` 记录 `default_layer`（平铺作用域）与 `purpose_defaults`（用途作用域），issue #159 已取代 #132 的 `purpose_layers` 指针方案
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `data/calibration/colors/{waypoint}.json`

## 关键约定

- **后端注入**：`config.vision_backend`（"vm" | "opencv"，定义于 `src/embodied_agent/config.py`，.env 用 `VISION_BACKEND`）在 `src/embodied_agent/cli.py` 组合根处切换——opencv 走 `OpenCVDetectBackend.load_all()`，vm 走 `VmDetectAdapter(vm_client, transform)`（与 RobotService 共享同一 transform 实例）。
- **OpenCV 检测策略（显式化）**：`DetectionService.SearchPolicy` 定义三条策略，调用方必须显式选择，禁止静默退化。
  - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用。有档案且档案路径检出为空时，会用默认阈值做一次旁路试检；若旁路命中则记 warning「颜色档案疑似过期，请重新标定」（action=`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义（issue #193）。
  - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
  - `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**保持旧行为。
- **单例接线**：`cli.py` 组合根创建 `DetectionService` 全局单例，注入 `OpenCVDetectBackend.load_all()` 与 `create_router()`；`ColorProfileStore` 随该单例全局共享，标定页写盘与 OpenCV 后端/GUI 路由检测缓存天然一致（issue #94）。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
> **实现演进说明（issue #159，2026-08-01）**：#132 的 `_meta.json` 用途指针已被**用途文件夹隔离存储**取代。`tray_floor` / `tray_block_top` 不再是指向某层的不可见指针，而是 `{waypoint}/{purpose}/` 子文件夹；物理含义与存储位置完全对应，杜绝"多个目标共享同一参数"的黑户层。缺层不再回退默认层，避免 #125 同类撞机风险。下段已按 #159 重写。

- **多层标定与层用途（issue #159）**：同一观察位可在不同高度各建一层，有用途观察位按用途分子文件夹存储，运行时按（用途, 层）取模型。
  - 机制基石：扫点时标记物全程静止、相机纯平移，世界坐标由机械臂恒等式 `world = F + (P_obs − Pᵢ)` 合成，因此任意高度平面都可用同一流程建层（色卡平放槽底 = 托盘底板层；物块放槽里 = 槽内物块层）。
  - 用途枚举与物理含义：`tray_floor`（托盘底板层，槽底，即物块下表面）与 `tray_block_top`（槽内物块层，物块上表面）。`PURPOSE_LABELS` 提供中文标签，`PURPOSE_WAYPOINTS = {"target_area_obs"}` 定义在 `homography.py`（从 `routes.py` 移入）。
  - 存储契约：无用途观察位仍平铺 `{waypoint}/{layer}.json`；有用途观察位按 `{waypoint}/{purpose}/{layer}.json` 隔离；`_meta.json` 的 `purpose_layers` 指针字段已退役。平铺作用域用 `default_layer` 标记默认层，用途作用域用 `purpose_defaults: {purpose: layer}` 标记默认层。有用途观察位目录下的平铺旧文件一律无视（不扫描/不列举/不加载）。
  - 层管理 API：`set_purpose_layer` 已删除；`purpose_layer_name` 改为"用途文件夹的默认层"；`list_layers` / `default_layer_name` / `set_default_layer` / `delete_layer` 全部加 `purpose` 参数；`delete_layer` 删空用途文件夹时移除空目录。
  - 消费点：`find_tray` / `detect_trays` / `confirm_placed` / `find_tray_detailed` 缺省时按 `tray_floor` 取层解算托盘 XY；`place_anchor_z()` 提供 `tray_block_top` 文件夹默认层的 `anchor_z`，由 `VisionService._wrap_tray` 覆写为 `TrayObject.z`（放置工作高度）。
  - 零跨用途回退（issue #159）：`OpenCVDetectBackend.place_anchor_z` 不再回退默认层，缺槽内物块层返回 `None`；`VisionService._wrap_tray` 在 `place_anchor_z` 为 `None` 时抛 `CalibrationNotReadyError`（`purpose=PURPOSE_TRAY_BLOCK_TOP`）。显式传层的调试/校核路径不做 z 覆写。
  - 链路签名：`detect` / `detect_with_evidence` 新增 `purpose` 关键字参数；`DetectBackend` 与 `EvidenceBackend` 协议同步增加；`VmDetectAdapter` 忽略该参数（VM 无层概念）。`CalibrationNotReadyError` 新增 `purpose` 字段，错误消息含用途标签。`runtime_readiness` 对有用途观察位按用途逐条检查（item 新增 `purpose` 字段）。
  - `TrayObject.z` 语义：托盘 XY 在底板层解算，但 z 是放置工作高度（槽内物块层文件夹默认层的 `anchor_z`）；显式传层的调试/校核路径不做 z 覆写。
- **协议扩展方式**：视觉侧改协议（如规划中的 V3：请求携带机器人位姿 x,y,r、VM 直接返回世界坐标）时，新增 `VmProtocolV3` 策略类并注册进 `protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- VM 无标定层/图像证据概念：VmDetectAdapter 的 reload/remove 是空实现，`VisionService.evidence_backend` 对 VM 后端返回 None（isinstance 判能力），带证据检测仅 OpenCV 可用。
- **畸变与精度（issue #142）**：当前链路不纠畸变；真机实测表明，在工作包络 r≤980px 范围内镜头畸变低于噪声底——标定残差 0.1px 级平坦、边缘 30mm 物块边长 29.5~30.2mm 无半径趋势、静态物边缘重复测量 σ=0.04mm。超出该半径范围未测。量化评论与原始数据见 GitHub issue #142 评论：https://github.com/lscatfish/Embodied-Intelligence/issues/142#issuecomment-5146220499。issue 保持 open 半关闭；重开条件：业务进入 r>1000px / #132 修完复验仍超差 / 换相机镜头。
- 调用方面向 DetectBackend Protocol 编程，不要 isinstance 下转到具体后端类。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
