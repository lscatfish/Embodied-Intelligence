# vision/ — 视觉模块

一句话定位：VisionMaster（VM）TCP 检测 + OpenCV 自建检测双后端，统一输出机器人基坐标系绝对坐标（米）的检测服务。

## 文件地图

- `vm_client.py` — VmClient：VM TCP 连接层（继承 TcpLineClient，CRLF 一问一答串行），只管收发，不解析协议
- `protocol.py` — VM 协议策略层：VmProtocol 抽象 + VmProtocolV2（请求构造/响应解析）；`create_protocol(name)` 按配置名实例化
- `vm_adapter.py` — VmDetectAdapter：VM 检测结果（相机系 mm）经 CoordinateTransform 解算为基坐标（米）；忽略 waypoint/layer
- `backend.py` — 检测后端接缝：DetectBackend Protocol（两后端都实现）+ EvidenceBackend Protocol（仅 OpenCV 实现，富证据能力）
- `service.py` — VisionService（检测路由 + 同色消歧，消歧阈值 20mm 基坐标）+ WorldState（已放置状态/建图缓存，唯一事实来源）
- `models.py` — VisionObject/BlockObject/TrayObject 数据类（携带绝对坐标、capture_pose，可产出 PickTarget）
- `colors.py` — 颜色映射：中文（AI 输出/播报）↔ 英文大写（VM 命令）
- `opencv/backend.py` — OpenCVDetectBackend：组合 detector + homography，多层标定（"waypoint@layer"），支持标定热更新
- `opencv/detector.py` — HSV 颜色块检测管线（6 色同逻辑，仅阈值不同）
- `opencv/homography.py` — HomographyModel：像素 → 世界坐标映射；标定存 `data/calibration/homography/{waypoint}/{layer}.json`
- `opencv/color_profile.py` — 颜色档案：标定时采样 HSV 分布，检测时编译为过滤档案；存 `data/calibration/colors/{waypoint}.json`

## 关键约定

- **后端注入**：`config.vision_backend`（"vm" | "opencv"，定义于 `src/embodied_agent/config.py`，.env 用 `VISION_BACKEND`）在 `src/embodied_agent/cli.py` 组合根处切换——opencv 走 `OpenCVDetectBackend.load_all()`，vm 走 `VmDetectAdapter(vm_client, transform)`（与 RobotService 共享同一 transform 实例）。
- **VM 协议切换**：`config.vm_protocol`（.env `VM_PROTOCOL`）经 `create_protocol()` 注入 VmClient。
- **坐标系约定**：统一绝对坐标（基坐标系，米），angle 为世界系逆时针正（= Rz，度）。VM 报"图像顺时针为正"，协议层解析时已取反；OpenCV 侧 transform_angle 直接输出世界系角。完整约定见 `docs/design/coordinate-system.md`；VM 报文权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。
- **协议扩展方式**：视觉侧改协议（如根 AGENTS.md 待完成项的 V3：请求携带机器人位姿、VM 直接返回世界坐标）时，新增 `VmProtocolV3` 策略类并注册进 `protocol.py` 的 `_PROTOCOLS` 表，再把 .env 的 `VM_PROTOCOL` 切到新 name——业务层（VisionService/任务对象）不动。

## 注意事项

- VM 无标定层/图像证据概念：VmDetectAdapter 的 reload/remove 是空实现，`VisionService.evidence_backend` 对 VM 后端返回 None（isinstance 判能力），带证据检测仅 OpenCV 可用。
- 调用方面向 DetectBackend Protocol 编程，不要 isinstance 下转到具体后端类。
- 消歧与占用比较只在基坐标系进行（不同拍照位姿下相机坐标不可比）。
- capture_pose 由 VisionService 在检测时记录，缺失时 to_pick_target/to_place_target 会抛错。
