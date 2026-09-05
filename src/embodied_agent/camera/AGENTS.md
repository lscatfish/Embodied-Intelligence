# camera/ — 相机能力模块

一句话定位：全局相机模型的数学内核与存档生命周期——多高度扫点标定 + 畸变自标定 + 任意平面/任意位姿解算（`model.py`）与单文件持久化、内容指纹、「写入即通知」热更新（`store.py`）。模型数学与存档生命周期是 vision（解算）与 calibration（标定会话）的共同下游，独立成模块后双方消费均为合法向下依赖（issue #717/#679）。

## 文件地图

- `model.py` — GlobalCameraModel 全局相机模型（#590）：固定朝向下单应结构列（h1/h2 不变，h3 = h3_ref + t·w − Δx·h1 − Δy·h2 对相机平移与目标面高度严格线性，针孔+去畸变下精确）；多档扫点结构化 DLT（12 未知量跨档共享）+ Nelder-Mead 畸变自标定（k1,k2,p1,p2；焦距标称、主点画面中心）；`transform/transform_points/world_to_pixel/transform_angle` 与多目射线数学（issue #1332 / ADR 0030：`projection_matrix_for_contact` 接触坐标 3x4 投影矩阵（contact_z 取平面 touch_z 时与 world_to_pixel 严格一致，L0 回归锚）、`pixel_ray_for_contact` 像素→世界系射线（光心 + 单位方向，病态抛 `CameraGeometryError`）、`reproject_contact_point` 三维点重投影、模块级 `triangulate_rays` 多帧联合三角化（Σ(I−ddᵀ) 最小二乘，逐帧残差/条件数/最大横向基线/视差角，近共线显式拒绝））；单目估高 `estimate_plane_touch_z` 已随 issue #1332 退役删除；`calibrate` 是唯一求解入口（每档点对 ≥ `MIN_POINTS_PER_TIER`(6) 工程鲁棒性阈值公开常量——扫点会话 start 闸与 finish 校验同源引用，issue #1042）；`optical_footprint_xy` 是光心归中原语（#670 期 2，motion/optical_centering 消费）。`SweepTier`/`CameraModelQuality` 值对象同文件；`transform_angle` 的规范角数学复用 `robot_protocol.placement_math.canonical_angle_from_corners`
- `store.py` — CameraModelStore 全局相机模型持久化（#590）：`runtime_config/calibration/camera_model.json` 单文件 = 模型（结构列 + 畸变 + 基准位姿 + 质量）+ 平面存档 `PlaneArchives`（槽底/台面接触高度 + `revision`（#1397：每次平面保存单调 +1，动作目标组装方据此校验支持平面未过期；旧档案无 revision 键加载默认 0、内容 sha 按盘上形态兼容校验，schema_version 保持 1 不升——升版会整体拒载现场旧文件），可空——平面未标定落 None）+ revision 指纹（内容 SHA）；杯尖偏心 w 不再随模型发布（issue #735：领域上属工具标定，独立落 `calibration/tool/` 的 `ToolCalibrationStore`，失效链经指纹第三键 `cup_eccentricity` 触发）；`publish` 支持 plane_archives 缺省（仅模型标定时平面未标定），`update_plane_archives`（平面标定完成：重写存档 + 重算 content_sha256/fingerprint + 通知，模型不变、失效链随指纹变化触发一次）；「写入即通知」为内置订阅机制（issue #401 同款：多订阅者列表，写入路径持久化完成后逐个广播、单订阅者异常不阻断其余），构造参数 `on_change` 保留为注册首订阅者的便捷写法；进程内唯一生产实例在 cli 组合根创建，订阅全部在组合根注册——`register_camera_model_subscribers`（vision 热更新/placement_correction 刷新/placement_compensation 刷新）一处（杯尖偏心内存快照刷新归 tool store 的 `on_change`，见 cli 组合根 `_on_tool_change`，校正栈提供者是同步调用不现读盘）。**运行时畸变开关（issue #670 期 1）**：模块级 `effective_camera_model(stored, *, distortion_apply)` 是关闭畸变时「零畸变等效模型 + 等效指纹」的唯一实现——apply=True 原样返回（不包装指纹，历史经验不失效），apply=False 返回 replace 副本（model.distortion=(0,0,0,0)，fingerprint=sha256({"base":原指纹,"distortion_apply":False})，content_sha256 保持原值校验盘文件原文）；backend 构造/load_all 与放置指纹解析一律复用，禁止自行置零；等效指纹翻转 → 补偿经验按失效语义自动作废（诚实清零）；`CAMERA_MODEL_CONFIG_ITEM` 现场配置项描述符（#813：camera_model.json 只校验不补建——缺失=未标定合法，组合根 `cli.runtime_config_items()` 装配）

## 关键约定

- **依赖方向（红线）**：本模块只许向下 import——`robot_protocol`（底座）/ 顶层骨架（`atomic_io`）/ 标准库 / numpy / cv2；**零 embodied_agent 领域层（robot/vision/calibration/motion/agent/gui）import**。消费方：vision（解算后端/服务）、calibration（标定会话/指纹）、motion（光心归中）、gui/cli（组合根与路由装配）——全部向下引用本模块
- **存档路径与代码位置解耦**：`runtime_config/calibration/camera_model.json` 是存档约定（规范 §2.3 存档兼容），文件路径不随模块代码位置变化，现场零迁移
- **纯数学与生命周期分层**：`model.py` 不拥有存储身份、指纹与热更新生命周期（store 层职责）；`store.py` 不做几何解算
- **标定会话编排不在本模块**：扫点会话（locate/sweep/review 三步序列，杯尖双触已拆出）归 `calibration/homography/sweep.py`，平面标定归 `calibration/plane/session.py`，杯尖偏心双触归 `calibration/tool/session.py`（issue #735）；本模块只提供 `calibrate` 求解入口与 store 读写
- **多目射线批处理不在本模块**：状态机/候选选择/证据归 `vision/multiview.py`（解算消费方）；单目估高批处理已随 issue #1332 退役删除
- **测试**：数学与 store 专属测试在 `tests/embodied_agent/camera/`（`test_camera_model.py` L0 合成几何 / `test_camera_model_store.py` 含字节级 golden）；共享替身 `tests/embodied_agent/vision/camera_model_testkit.py`（合成投影 oracle + 后端组装，vision/gui/simulator/agent 各测试目录共用）

## 兼容声明（规范 §2.3 少兼容）

- **`_KEY_ABSENT` 读兼容分支删除时限**：`store.py` 中 `_KEY_ABSENT` 哨兵 + `load()`/`_content_sha256` 双 sha 公式是「含 `cup_eccentricity_xy` 键的旧文件」读兼容——含键旧文件仍可读、值被忽略、无迁移（偏心一次性重测）；issue #735 起 `publish` 停写该键，新发布回到无键公式。删除条件 = 现场相机模型文件全部经新版重发布（无 `cup_eccentricity_xy` 键），预计 2026 年秋季赛前复标后到期；到期时连同 `tests/embodied_agent/camera/test_camera_model_store.py` 的含键 golden 用例一起删、只留无键公式（测试与兼容代码同生共死）
