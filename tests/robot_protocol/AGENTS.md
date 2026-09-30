# tests/robot_protocol/ — 中立协议底座直测（姿态数学 + 协议契约）

`robot_protocol` 是 Agent 与 Simulator 共用的线路协议原语（位姿值类型 + 姿态数学 + 速度挡位），语义单点实现、不漂移（ADR 0017 / issue #448）；本目录为纯 Python L0 直测，无替身、无 I/O。

## 文件词典

- `test_placement_math.py` — `canonical_angle_from_corners` 规范角原语 L0（issue #261/#386/#717）：4 角点 → [-45°,45°)，mod-90 折叠 + 4θ 圆平均；w/h 交换（角点起点平移）不变性、折叠期望值、输出范围、±0.5 单位噪声鲁棒——GlobalCameraModel 角解算与板位姿框角共用数学的单点锁（原锁在 vision tracer 的 HomographyModel 族，随该孤儿退役下沉）。
- `test_pose.py` — `robot_protocol.pose` 四元数→旋转矩阵原语直测（issue #526 搬移落点）：单位四元数与三轴 +90° 已知值断言，矩阵约定（基系向量 = R @ 局部系向量，与 `rotate_vector` 同约定）经一致性互证。
- `test_robot_protocol.py` — 底座协议契约：`RobotPose.to_dict` 全字段 `float()` 包装序列化指纹（标定层内容指纹对其取 SHA-256，逐位漂移即全量层失效，issue #399）、dict/command_string 往返、RPY↔四元数往返、`normalize_quaternion` 规范（qw 非负、零四元数报错）、quaternion 乘法/逆/夹角/向量旋转；速度挡位 `normalize_speed_gear`（大小写/空白归一、非法挡位报错）与 `PickPlaceSpeeds.normalized()`。

---
写/改测试前先读 [`tests/AGENTS.md`](../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
