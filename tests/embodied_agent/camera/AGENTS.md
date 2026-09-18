# tests/embodied_agent/camera/ — 全局相机模块测试

issue #590/#1811/#1863 切片：模型合成几何 L0 + 持久化 L1 + 有效焦距估计 L0；场景常数与投影 oracle（project/flange_pose）
复用 `vision/camera_model_testkit.py`（sys.path 跨目录 import）。

## 文件词典

- `test_camera_model.py` — GlobalCameraModel 合成几何 L0（issue #590 Slice A）：观测像素由 cv2.projectPoints 独立 oracle 生成（不复制生产投影代码）；干净标定精确恢复几何、任意位姿/平面变换、单点与批量一致、噪声标定亚毫米、损坏档一致性识别、序列化往返、输入校验、solve_distortion 畸变置零、世界偏移通道（issue #1863：出口统一移位/互逆/非零才落键）
- `test_camera_model_store.py` — CameraModelStore 持久化 L1（issue #590 Slice B）：发布/加载往返与指纹一致、重发布换指纹、篡改文件拒载、写入即通知订阅者、平面存档更新、杯偏心存档与内容 sha、无偏心键旧格式载入、effective 相机模型畸变开关语义与指纹解析、焦距估计诊断存档（issue #1811：发布/往返/篡改拒载、无诊断旧格式兼容、平面更新透传诊断）、世界偏移进指纹与旧 JSON 零偏移兼容（issue #1863）
- `test_camera_intrinsics.py` — 有效焦距估计 L0（issue #1811）：参数化内参 cv2 投影 oracle（分辨率/焦距/姿态/噪声可变，文件内扩展）；先验 0.7/1.0/1.3× × 零/强畸变 × 1280/3072 尺度恢复真值焦距、结构退化拒绝、renormalize 全视野等价（<1e-7px）与「只改 f 不配 k」反例、协调闸（留出验证 estimated/unstable/unobservable 三态、2mm 跨度×噪声拒绝、held-out 超闸拒绝、零畸变候选不重解畸变）

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
