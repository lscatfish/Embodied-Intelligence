# tests/embodied_agent/camera/ — 全局相机模块测试

两件均为 issue #590 切片：模型合成几何 L0 + 持久化 L1；场景常数与投影 oracle（project/flange_pose）
复用 `vision/camera_model_testkit.py`（sys.path 跨目录 import）。

## 文件词典

- `test_camera_model.py` — GlobalCameraModel 合成几何 L0（issue #590 Slice A）：观测像素由 cv2.projectPoints 独立 oracle 生成（不复制生产投影代码）；干净标定精确恢复几何、任意位姿/平面变换、单点与批量一致、噪声标定亚毫米、损坏档一致性识别、序列化往返、输入校验、solve_distortion 畸变置零
- `test_camera_model_store.py` — CameraModelStore 持久化 L1（issue #590 Slice B）：发布/加载往返与指纹一致、重发布换指纹、篡改文件拒载、写入即通知订阅者、平面存档更新、杯偏心存档与内容 sha、无偏心键旧格式载入、effective 相机模型畸变开关语义与指纹解析

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
