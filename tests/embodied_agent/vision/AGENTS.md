# tests/embodied_agent/vision/ — 视觉链路测试：OpenCV 检测、标定 API 与数据集回归

覆盖检测数学（L0 独立 oracle）、检测器/服务/REST 标定 API（L1）、真机照片数据集回归；数据集类测试以数据在场为守卫，缺失整体跳过。

## 文件词典

- `camera_model_testkit.py` — camera 域测试的场景常数与投影 oracle 单一定义处：合成观测经 cv2.projectPoints 独立 oracle 生成（不复制生产投影），另提供相机模型发布与后端组装工厂；vision/vm 及 gui/simulator 等跨目录经 sys.path 复用。
- `color_testkit.py` — vision 测试颜色名单一事实源：中文色名锚点（`ZH_RED` 等，测试侧唯一定义处）+ 英文色名自生产 `robot_protocol.colors.ZH_TO_EN` 派生（`EN_RED` 等）+ 英文六色全集 `COLORS_EN`；数据集真值契约（检出数/像素/容差/照片名）留各测试文件。
- `pool_cache.py` — Pool 回归检测结果文件缓存（测试设施，不进 src）：内容寻址 key（照片字节 + 档案 + 检测源码 + 库版本）落盘 `.pytest_cache/pool_detection/`，xdist 下每张照片全进程只算一次，输入任一变化自动全量失效。
- `vm/` — VmClient（采图链路）/断线重连/协议策略测试，见 [`vm/AGENTS.md`](vm/AGENTS.md)；VM 检测适配器测试已随 #1333 退役删除。
- `test_backend_color_profile.py` — `OpenCVDetectBackend` 颜色档案接线：按观察位编译 profile 与热更新、find_candidates。
- `test_backend_protocol.py` — 采图后端配置（VISION_CAPTURE_BACKEND 默认 vm）与 DetectBackend Protocol 骨架（运行时可校验、签名镜像锁 #590 契约）。
- `test_frame_source.py` — `FrameSource` Protocol、VM 适配器生命周期委托、采图注册表与 VM 采图/MVS 互斥守卫（#1333 采图侧）。
- `test_mvs_capture.py` — MVS 选机纯规则与 `MvsFrameSource` L1：线程卸载、原子 JPEG 发布、失败清理、探活/关闭/热更新目录；fake 仅替代厂商 SDK I/O。
- `test_calibration_api.py` — GUI 多高度标定 API：homography 会话 REST 面、anchor 校验、会话 jog、完整会话流（扫点 → finish → table → 发布，testkit 假检测按投影 oracle 按当帧臂位姿生成像素）、plane 标定 API、tip touch。
- `test_calibration_dataset.py` — calibration_20260731 真机标定集重放：labels.json 点对重放 calibrate 对齐当时落盘结果（8 点/9 点 N 点泛化真机数据）+ skipped 照片检测负样本回归；数据缺失整体跳过。
- `test_color_calib_api.py` — 颜色标定 REST API 完整链路（TestClient 进程内）：拍照取候选 → 提交采样 → 查档案 → 删样本。
- `test_color_profile.py` — `sample_color_region` 纯函数 + 采样合并 + `ColorProfileStore` 持久化。
- ~~`test_confirm_placed_double_frame.py`~~ — 已随 #1333 删除（锁 VM 旧口径"托盘色消失即成功"；双帧复核语义由 `test_measure_placement.py` 在落槽测量路径锁定）。
- `test_detect_all_equivalence.py` — detect_all 等价性：同图同参下与逐色 detect 逐位等价（数量/中心/角度/面积/角点全字段深比较），覆盖档案路径与默认阈值/洗白增强路径。
- `test_detect_colors.py` — detect_colors 一图多色：一次拍照一次 imread 的多色入口（多色入口只调一次、各色共用同图），各色结果与逐色 detect_with_evidence 等价（站位外循环建图的视觉层支撑）。
- `test_detection_service.py` — `DetectionService` 策略行为矩阵：仅档案/无档案回退默认/仅默认/并集去重/过期档案警告/多色共享（detect_multi 逐色等价 + 档案状态 + 旁路告警语义保持）。
- `test_full_image_regression.py` — pack4 真机照片全图回归：模拟颜色标定流程生成档案，对 source/target 首张基准坐标断言（容差 40px），画框结果图导出供人工过目。
- `test_gamma_robustness.py` — 02 组 Gamma 洗白照片鲁棒性交叉回归：confirmed 点必须检出且像素误差 ≤15px、世界坐标 ≤2mm；历史 skipped 照片默认策略必须检出；pack4 交叉基线。
- `test_grid_shapes.py` — N 点标定网格形状：GridShape 对象体系、start shape 参数、形状端点；多高度会话下按 per-tier 点数推进游标/越界/收尾。
- `test_homography_calibration.py` — 九点标定流程 + 持久化精度。
- `test_image_selector.py` — `latest_capture_image` 选择器 L0 单测（issue #1029 收敛后唯一锁定点）：不存在/空目录与非拍照文件忽略 → None、按拍照文件名取全局最新（.jpeg/.jpg 并存亦取最新）、接受 str 路径。
- `test_issue141_washed_colors.py` — gamma 洗白双绿识别回归：低饱和绿托盘样本可采可入库全图双命中零误检、默认路径自适应 S 增强兜底、增强开关只作用于洗白图。
- `test_measure_placement.py` — `measure_placement` 落槽测量（生产放置确认与补偿学习共用唯一落槽语义）：统一双帧复核、最近点消歧、槽位容差判定、exclude_near 排除收编。
- `test_multipoint.py` — 标定 pose 持久化（全局相机模型）。
- `test_opencv_colors.py` — 全 6 色检测：单色检出、一图多目标、噪声鲁棒。
- `test_opencv_detector_profile.py` — 检测器 profile 模式：HSV 范围并集 + 面积窗口驱动检测，缺省行为不变。
- `test_opencv_smoke.py` — OpenCV 后端端到端冒烟：合成模型发布进 store，真实检测链路把红色方块解回已知世界坐标。
- `test_opencv_tracer.py` — tracer bullet：红块检测 → 单应 → 世界坐标端到端（ColorDetector/HomographyModel/DetectBackend 三层）。
- `test_pool_cache.py` — `PoolResultCache` 单元：key 稳定与输入变化失效、原子写幂等、损坏容错、同 key 不重算（tmp_path 隔离）。
- `test_pool_regression.py` — 托盘区检测回归：pack4 真机照片 + 配套颜色档案逐色检出数区间断言与汇总表（含遮挡期已知双检/零检现象），画框图导出供人工过目。
- `test_review_fixes.py` — 检测 async to_thread、全局相机模型位移吸收（只留朝向闸 ≤1°，z 为逐检测估高）、标定真实检测接入。
- `test_selection_evidence.py` — 视觉定位详细结果：最终选择与业务消歧同源（find_tray_detailed 暴露同色排除与所选候选一致）、颜色标定可用性跟随后端类型。
- `test_capture_observation.py` — 观察采图入口（#1333 方案 §4）：capture_observation 唯一采图（fake FrameSource 计数）、九色/六色口径按 site 先验、槽线融合 direct_line/direct_color、detect_observation 不再采图、朝向闸。
- `test_service_opencv.py` — VisionService OpenCV 集成：适配器输出绝对坐标米、槽/方块平面语义分流（槽底存档平面 vs 逐检测估高）、模型未就绪显式 CalibrationNotReadyError。
- `test_service_pick_place_targets.py` — 抓放目标组装行为矩阵（全仓高度语义单点）：build_pick_target/build_place_target/block_top_touch_z 全触摸链分支，期望值由 testkit 存档常数独立手算（oracle）。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
