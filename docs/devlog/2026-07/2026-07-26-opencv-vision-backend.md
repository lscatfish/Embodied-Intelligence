# 2026-07-26 OpenCV 视觉检测后端

## 修改文件

### 新增
- `src/embodied_agent/vision/backend.py` — DetectBackend Protocol 定义
- `src/embodied_agent/vision/opencv/__init__.py` — 子包
- `src/embodied_agent/vision/opencv/detector.py` — HSV 颜色块检测管线（6 色复用）
- `src/embodied_agent/vision/opencv/homography.py` — HomographyModel（标定 + 映射 + 持久化）
- `src/embodied_agent/vision/opencv/backend.py` — OpenCVDetectBackend（组合 detector + homography）
- `tests/vision/test_backend_protocol.py` — Protocol 骨架测试
- `tests/vision/test_opencv_tracer.py` — Tracer bullet 端到端测试
- `tests/vision/test_opencv_colors.py` — 6 色 + 阈值配置化测试
- `tests/vision/test_homography_calibration.py` — 标定精度 + 持久化测试
- `tests/vision/test_service_opencv.py` — VisionService 集成测试
- `tests/vision/test_calibration_api.py` — GUI 标定 API 测试
- `tests/vision/test_opencv_smoke.py` — 端到端冒烟测试
- `tests/vision/test_multipoint.py` — 多点采样位移补偿测试
- `tests/vision/test_review_fixes.py` — Review 修复验证测试
- `README.md` — 修复 hatchling 构建缺失

### 修改
- `pyproject.toml` — 新增 `[vision]` extra (opencv-python>=4.8)
- `src/embodied_agent/config.py` — 新增 `vision_backend` 配置项
- `src/embodied_agent/vision/models.py` — VisionObject 新增 `world_frame` 字段
- `src/embodied_agent/vision/service.py` — 支持 backend 注入 + waypoint 参数 + 世界坐标分支
- `src/embodied_agent/gui/routes.py` — 九点标定 API（6 个端点）+ image_dir 参数
- `tests/gui/test_routes.py` — 修复 config.save() 写入真实 .env 的 bug

## 功能点

1. **VISION_BACKEND=vm|opencv 一键切换**：上层任务对象无感知
2. **HSV 颜色检测管线**：6 色完全复用，阈值 JSON 配置化
3. **Homography 坐标映射**：每个观察位一套标定，像素→世界坐标
4. **九点标定 GUI API**：collect（真实检测）→ confirm（GETPOSE）→ finish（计算+保存）
5. **多点采样位移补偿**：K 点采样 + 平均，单次标定支持多拍照位
6. **asyncio.to_thread**：CPU 密集 OpenCV 操作不阻塞事件循环
7. **同色消歧共享**：两个后端共用 VisionService 层消歧逻辑

## 测试结果

- 337 passed, 6 skipped, 0 failed
- 原有 284 测试零回归
- 新增 53 个测试（Protocol/检测/标定/集成/API/冒烟/多点/Review 修复）

## 设计决策

- OpenCV 不侵入 VM：两条完全独立的检测+解算链路
- 标定时人工对齐吸盘 → GETPOSE 记录法兰位姿 → 隐式吸收法兰↔吸盘偏移
- 角度从世界坐标角点反算（不用像素空间角度，避免透视畸变）
- 位移补偿：`世界坐标 += (当前pose - 标定pose) * 1000`

## 遗留 / 下一步

- [ ] 真实 9 点标定照片集成测试（待视觉团队提供数据）
- [ ] 上机联调验证实际精度 <2mm
- [ ] 前端校核页 UI（当前只有 API，前端页面待实现）
- [ ] VisionService vm=None 时 is_connected/probe 的守卫（Warning 级）
- [ ] waypoint 参数路径遍历校验（Warning 级）
