# camera/ — 相机能力模块

一句话定位：全局相机模型的数学内核与存档生命周期——多高度扫点标定 + 畸变自标定 + 任意平面/任意位姿解算（`model.py`）与单文件持久化、内容指纹、「写入即通知」热更新（`store.py`）。原分别属 `vision/opencv/camera_model.py` 与 `calibration/camera_model_store.py`，issue #717 裁决独立成模块：模型数学与存档生命周期是 vision（解算）与 calibration（标定会话）的共同下游，归属任一侧都构成同层交叉，独立后双向消费均为合法向下依赖（#679 D2 交叉收敛）。

## 文件地图

- `model.py` — GlobalCameraModel 全局相机模型（#590）：固定朝向下单应结构列（h1/h2 不变，h3 = h3_ref + t·w − Δx·h1 − Δy·h2 对相机平移与目标面高度严格线性，针孔+去畸变下精确）；多档扫点结构化 DLT（12 未知量跨档共享）+ Nelder-Mead 畸变自标定（k1,k2,p1,p2；焦距标称、主点画面中心）；`transform/transform_points/world_to_pixel/transform_angle` 与单目估高 `estimate_plane_touch_z(area_px, center_px, *, capture_pose, size_mm)`（面积口径 #639：掩码像素面积 + 质心二分反解；掩码面积在畸变图像域量得，先按质心处畸变映射局部 Jacobian 折算到去畸变域，再按质心世界点处单应 Jacobian 行列式换算世界面积）；`calibrate` 是唯一求解入口；`optical_footprint_xy` 是光心归中原语（#670 期 2，motion/optical_centering 消费）。`SweepTier`/`CameraModelQuality` 值对象同文件。`transform_angle` 的规范角数学复用 `robot_protocol.placement_math.canonical_angle_from_corners`（#717 随模块下沉底座）
- `store.py` — CameraModelStore 全局相机模型持久化（#590）：`runtime_config/calibration/camera_model.json` 单文件 = 模型（结构列 + 畸变 + 基准位姿 + 质量）+ 平面存档 `PlaneArchives`（槽底/台面接触高度，字段本可空——模块 1 发布时平面未标定落 None）+ 杯尖偏心 `cup_eccentricity_xy`（双触测量 w，issue #658，可空——未测量抓取回退置零；v1 旧文件无此键按旧公式校验，首次重发布即写新格式）+ revision 指纹（内容 SHA）；`publish` 支持 plane_archives 缺省（模块 1 只发模型），`update_plane_archives`（模块 2 平面标定完成：重写存档 + 重算 content_sha256/fingerprint + 通知，模型不变、失效链随指纹变化触发一次）；「写入即通知」为内置订阅机制（issue #401 同款：多订阅者列表，写入路径持久化完成后逐个广播、单订阅者异常不阻断其余），构造参数 `on_change` 保留为注册首订阅者的便捷写法；进程内唯一生产实例在 cli 组合根创建，订阅（vision 热更新/placement_correction 刷新/placement_compensation 刷新/migration）全部在组合根注册。**运行时畸变开关（issue #670 期 1）**：模块级 `effective_camera_model(stored, *, distortion_apply)` 是关闭畸变时「零畸变等效模型 + 等效指纹」的唯一实现——apply=True 原样返回（不包装指纹，历史经验不失效），apply=False 返回 replace 副本（model.distortion=(0,0,0,0)，fingerprint=sha256({"base":原指纹,"distortion_apply":False})，content_sha256 保持原值校验盘文件原文）；backend 构造/load_all 与放置指纹解析一律复用，禁止自行置零；等效指纹翻转 → 补偿经验按失效语义自动作废（诚实清零）；`CAMERA_MODEL_CONFIG_ITEM` 现场配置项描述符（#813：camera_model.json 只校验不补建——缺失=未标定合法，组合根 `cli.runtime_config_items()` 装配）

## 关键约定

- **依赖方向（红线）**：本模块只许向下 import——`robot_protocol`（底座）/ 顶层骨架（`atomic_io`）/ 标准库 / numpy / cv2；**零 embodied_agent 领域层（robot/vision/calibration/motion/agent/gui）import**。消费方：vision（解算后端/服务）、calibration（标定会话/指纹）、motion（光心归中）、gui/cli（组合根与路由装配）——全部向下引用本模块
- **存档路径与代码位置解耦**：`runtime_config/calibration/camera_model.json` 是存档约定（规范 §2.3 存档兼容），文件路径不随模块代码位置变化，现场零迁移
- **纯数学与生命周期分层**：`model.py` 不拥有存储身份、指纹与热更新生命周期（store 层职责）；`store.py` 不做几何解算
- **标定会话编排不在本模块**：扫点会话（anchor/tip/sweep/review 序列）归 `calibration/homography/sweep.py`，平面标定归 `calibration/plane/session.py`；本模块只提供 `calibrate` 求解入口与 store 读写
- **逐检测估高批处理不在本模块**：`estimate_touch_zs`（逐检测循环 + 越界跳过语义）归 `vision/opencv/touch_estimate.py`（解算消费方同包）
- **测试**：数学与 store 专属测试在 `tests/embodied_agent/camera/`（`test_camera_model.py` L0 合成几何 / `test_camera_model_store.py` 含字节级 golden）；共享替身 `tests/embodied_agent/vision/camera_model_testkit.py`（合成投影 oracle + 后端组装，vision/gui/simulator/agent 各测试目录共用）

## 验收与兼容（issue #818）

- **§8 五锚点验收（2026-08-24，issue #818）**：①契约+登记——消费方（vision 后端/服务、calibration 会话、motion 归中、cli/gui 组合根）全部向下 import 值对象与 store，「写入即通知」订阅注册集中在 cli 组合根（`register_camera_model_subscribers` + 杯尖偏心内存快照订阅两处）；②多步流程——本模块无（标定会话编排归 calibration，边界见上）；③反向依赖——只许向下（robot_protocol / atomic_io / numpy / cv2 / 标准库），零领域层 import；④测试接口断言——`tests/embodied_agent/camera/` 两件无私有断言；⑤算法开关——畸变三级语义 + 等效指纹链（#670 期 1）。结论：全五锚点通过。
- **`_KEY_ABSENT` v1 兼容分支删除时限（规范 §2.3 少兼容）**：`store.py` 中 v1 旧文件（无 `cup_eccentricity_xy` 键）兼容读取分支（哨兵 + `load()` + `_content_sha256`），删除条件 = 现场相机模型文件全部经新版重发布（含 `cup_eccentricity_xy` 键），预计 2026 年秋季赛前复标后到期。到期时连同 `tests/embodied_agent/camera/test_camera_model_store.py` 的 v1 字节级 golden 用例 `test_legacy_file_without_eccentricity_key_loads` 一起删（测试与兼容代码同生共死），删后派子代理全仓扫描相似残留。
