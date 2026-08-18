# 仿真视觉 TCP 服务（issue #406）

## 修改文件

- `src/embodied_agent/simulator/vision_server.py`（新增）：asyncio TCP 服务端，与 VmClient 全协议兼容
- `tests_simulator/test_vision_server.py`（新增）：8 项测试，含 detect_blocks 全链路集成验收
- `src/embodied_agent/simulator/__init__.py`：导出 SimVisionTcpServer / create_vision_server / MAX_CAPTURE_IMAGES
- `src/embodied_agent/simulator/AGENTS.md`：文件地图追加 vision_server.py

## 新增/变更功能点

- CRLF 分隔 ASCII 一问一答，与 `vision/vm_client.py`（TcpLineClient CRLF 变体）全兼容。
- `CAPTURE`：调 `SceneRenderer.render_jpeg(world)` 按当前法兰位姿出真渲染图，以
  `capture_filename()` 真机命名（00_YYYYMMDDhhmmssXXXX.jpeg）写 image_dir，回
  `SUCCESS;0;CAPTURE;`；目录管理对齐真机：保留最新 50 张（构造参数 max_images 可调），
  超出删最旧；Windows datetime 分辨率约 15.6ms，撞名按 +100µs 后推再试。
- `PING`：真机无 PING 命令，按协议 4.3 回 `ERROR;0;PING;`（VmClient 探活约定非空即在线）。
- 其他命令（含 RED/GREEN 等颜色命令）一律 `ERROR;0;<CMD>;`——不实现 VM BRANCH 颜色
  协议，视觉只走 OpenCV 链路（地图共识）。
- 故障注入：`capture_fail=True` 时 CAPTURE 不写图、回 `FAILED;0;CAPTURE;`（对齐冒烟服务）。
- 工厂 `create_vision_server(world, renderer, image_dir, host, port)`；世界与渲染器由调用方
  注入；start()/close() + async with；port=0 系统分配。
- 渲染为同步 CPU 操作直接在事件循环调用（1280×960 一帧实测 <100ms，docstring 注明理由），
  未用 run_in_executor。

## 测试结果

`uv run pytest tests_simulator/ -v` 全部通过（含本 ticket 8 项）：

- PING 探活（真实 VmClient.probe）
- CAPTURE 成功回执 + 真机命名文件可解码（960×1280）
- CAPTURE 按当前法兰位姿出图（两位姿两帧显著不同）
- 滚动保留上限（max_images=5 连拍 8 次剩最新 5 张）
- 非法命令/颜色命令/空行 ERROR 格式
- capture_fail 注入（FAILED + 不写图 + VmClient 抛 VmProtocolError）
- 真实 DetectionService 从 CAPTURE 落盘合成图检出红块（中心 ≈ 画面中央）
- **验收核心**：真实 VisionService + OpenCVDetectBackend 不经修改直连本服务，
  detect_blocks 全链路（CAPTURE → HSV 检测 → Homography 解算）检出红块，基坐标与
  仿真 ground truth 一致（<5mm），z=标定层 anchor_z，角度 ≈ 真值 yaw。标定层由仿真
  世界 ground truth 的像素↔世界点对（方块顶面 3×3 网格经 VirtualCamera 投影）现场
  生成，重投影误差 ≈ 0。

`uv run ruff check` / `ruff format` 全绿。

## 遗留问题或下一步

- 实测发现：默认拍照位（z=0.588 悬停工作台中央）下，偏离光轴较远的方块因侧面
  色带并入掩码，通不过检测器实心正方形约束（minAreaRect 长宽比 <0.90），只有近
  光轴方块与托盘槽（平面色块）能检出——这与真机"透视最明显的完整色块"行为一致，
  是渲染器保真度的体现而非缺陷；全链路测试因此采用多点采样同款做法（法兰移到
  目标块正上方再拍）。#409 端到端联调时拍照站位设计需注意该特性。
- detect_trays 全链路（托盘底板层 + 槽内物块层双用途层）未在本 ticket 验，留 #409
  端到端一并覆盖。
