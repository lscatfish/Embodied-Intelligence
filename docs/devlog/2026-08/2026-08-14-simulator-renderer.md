# 2026-08-14 服务端针孔透视渲染器（issue #404）

## 修改文件

- 新增 `src/embodied_agent/simulator/camera.py` — VirtualCamera 针孔内参 + 法兰安装外参 + 投影
- 新增 `src/embodied_agent/simulator/renderer.py` — SceneRenderer 抽象 + PinholeRenderer 软渲染
- 修改 `src/embodied_agent/simulator/__init__.py` — 导出新符号（VirtualCamera/CameraView/SceneRenderer/PinholeRenderer/BLOCK_FACE_BGR/capture_filename 等）
- 新增 `tests_simulator/test_renderer.py` — 渲染器测试 9 项
- 修改 `src/embodied_agent/simulator/AGENTS.md` — 文件地图追加 camera.py/renderer.py + 渲染器语义

## 功能点

- **VirtualCamera**：内参 1280×960、水平视场角 60°（fx=fy≈1108.5px，主点图像中心），命名常量可配；外参由法兰位姿 × ToolHead.camera_to_suction_dx/dy（法兰局部 XY）解算，相机刚性绑定法兰肩部（不吃弹簧压缩）；相机系=法兰系，朝下姿态 (0,1,0,0) 时光轴指基系 -Z，图像 u=基系 +X、v=基系 -Y；近裁剪面 0.01m。
- **PinholeRenderer**：台面（S=0 中性灰）/ 托盘板+六槽色块 / 任务卡（路径或 bytes 贴图走 warpPerspective，空引用画 "TASK 1/2" 占位卡）/ 六方块（顶面纯色 + 侧面平面着色=法线·固定光方向，AMBIENT 0.55 + DIFFUSE 0.45）；逐面片四角针孔投影 + fillConvexPoly，画家算法按深度先远后近 + 背面剔除；六色 BGR 对准检测管线色域中段（红 H=5 / 橙 17 / 黄 30 / 绿 60 / 蓝 110 / 紫 150）；被吸起方块顶面高度复用弹簧模型 tip_z 解算；种子化 ±2 像素强度噪声（random.Random.getrandbits 派生 numpy 子种子，不碰全局）。
- **接口抽象**：SceneRenderer ABC（render/render_jpeg），预留 WebGL 出图替换/混合模式。
- **capture_filename()**：真机同款 00_YYYYMMDDhhmmssXXXX.jpeg（XXXX=微秒高 4 位），src/ 侧唯一实现，供后续视觉 TCP ticket 存图复用。
- **四元数→旋转矩阵**：仓库现有实现（calibration/placement._rotate_vector、tool_tip._rotation_matrix）均为 calibration 私有符号，simulator 作为基底层不跨模块 import 私有符号，在 camera.py 内写最小实现并注明理由。

## 测试结果

- `uv run pytest tests_simulator/ -v`：29 passed（世界模型 20 + 渲染器 9），单测试 <5s。
- 渲染器测试覆盖：同世界同种子 render_jpeg 逐字节一致（含噪声流逐帧推进）；俯视正对场景方块中心投影与手算针孔数学一致（abs<1e-9）且像素为对应色；相机安装偏移正确平移光心；六方块 HSV 色相全部落在检测管线色域；台面灰 S=0 不误检；任务卡贴图 warp 成功（卡 1 贴图蓝出现、卡 2 占位白卡）；非法图片字节抛 ValueError；方块全移出视野空场景正常渲染；真机命名格式。
- `uv run ruff check/format src/embodied_agent/simulator/ tests_simulator/`：全部通过。

## 遗留问题 / 下一步

- 真实 OpenCV HSV 检测管线对合成图的集成验证归 #406（视觉 TCP ticket）。
- 合成图经 CAPTURE 落盘/走 VmClient 协议归后续 TCP ticket（capture_filename 已就绪）。
- 托盘槽内方块按"坐台面、板厚 6mm 凸出"渲染，槽沿有轻微穿插视觉误差，可接受。
