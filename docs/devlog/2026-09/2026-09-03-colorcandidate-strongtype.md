# ColorDetector 检测输出强类型化（#1333 决议 1，W1a）

## 变更内容

Issue #1333 grilling 3/7 决议 1：`ColorDetector` 检测输出从无 schema dict 原生重构为
`ColorCandidate` frozen dataclass（M0 批次已落 `vision/models.py`），dict 出口不留双轨，
全部下游同批迁移。

### 检测层（src/embodied_agent/vision/）

- `opencv/detector.py`：`detect -> list[ColorCandidate]`、`detect_all -> dict[str, list[ColorCandidate]]`，
  内部 `_detect_pipeline/_detect_matchers/_detect_with` 全链强类型（`_detect_with` 新增
  color_upper 透传以构造候选）；字段映射 dict["center_u"]/["center_v"] → `center_px=(u,v)`、
  area → `area_px`、color = 调用参数大写英文。
- quality 派生口径（主代理裁决）：新增静态方法 `_square_quality(rectangularity, aspect_ratio)`
  —— `rect_margin = clamp((rectangularity-0.75)/0.25, 0, 1)`、
  `aspect_margin = clamp((aspect-0.90)/0.10, 0, 1)`，quality = 两 margin 均值；面积规格一致性
  不进 detector quality（无相机高度信息，area_px 留给分类层）。为避免重复计算，抽
  `_square_metrics(corners_px, area_px)` 供 `is_square_block`（经 `_passes_square_gate`）与
  quality 共用；几何门语义逐位不变（rectangularity ≥ 0.75、aspect ≥ 0.90、包含合并 60%）。
- `opencv/detection_service.py`：`detect`/`detect_multi`/`find_candidates`/`_detect_union`
  全出口强类型；`find_candidates` 候选颜色落在 `ColorCandidate.color`。
- `opencv/backend.py`：`OpenCVDetectionBatch.detections`/`OpenCVPixelBatch.detections`/
  `detect_sync`/`detect_multi_sync`/`find_candidates` 强类型；`_solve_detections` 中心/角点
  改属性访问喂全局模型。
- `models.py`：`BlockFrameDetections.detections` 字段类型改 `tuple[ColorCandidate, ...]`
  （`ColorCandidate` 字段定义未动，M0 契约锁）。
- `service.py`：`SelectionCandidate.pixel`/`PlacementMeasurement.pixel` 改 `ColorCandidate`；
  首页识别框 wire 载荷经模块级 `_detection_payload` 序列化（前端 ImagePreview 契约字段不变）。
- `multiview.py`：候选选择/`_build_frame`/`_world_xy_mm` 全链属性访问，`_center_dict`/
  `_detection_quality` 辅助函数删除（detection_quality 直取 `candidate.quality`）。

### 消费层

- `calibration/homography/{scanner,locate,sweep}.py`：扫点/归中/复核链属性访问；
  REST 识别框载荷在 locate `_detection_payload` 与 `SweepRecord.confirm` 序列化边界构造
  （前端 HomographyView 契约字段不变）。
- `motion/optical_centering.py`：`CenteringResult.detection` 与 detect 注入缝改
  `ColorCandidate`。
- `gui/api/{color_calibration,calibration}.py`：find_candidates 结果在 REST 边界序列化为
  `{index, guessed_color, center_u, center_v, area, corners_px}`；标定识别路由 pixel/corners
  改属性取值。前端零改动（前后端通信契约严格保持）。

### 测试（断言口径不变，只改访问方式）

- `camera_model_testkit.consistent_detection` 与 `multiview_testkit.block_detections` 改产
  `ColorCandidate`（quality=None——testkit 不复刻生产 quality 派生数学）。
- `pool_cache.py` 增加 `candidate_to_json`/`candidate_from_json` 缓存编解码（缓存 key 含
  detector 源码内容，旧 dict 缓存自动失效）。
- 迁移文件：test_detect_colors、test_detection_service、test_backend_color_profile、
  test_opencv_detector_profile、test_service_opencv（间接）、test_detect_all_equivalence
  （深比较改全字段属性对）、test_full_image_regression、test_pool_regression（pack4 预期
  计数/中心断言数值原样）、test_pool_cache、test_gamma_robustness、test_issue141_washed_colors、
  test_opencv_colors/smoke/tracer、test_calibration_dataset、test_multiview_height、
  multiview_testkit、agent/test_{centered_measurement,optical_centering}、
  calibration/test_homography_sweep、gui/test_waypoint_zones、simulator/render/contract.py、
  simulator test_vision_webgl。

## 测试结果

- `uv run ruff format src/ tests/` + `uv run ruff check src/ tests/`：通过。
- `uv run pytest tests/embodied_agent/vision/ -q`：326 passed。
- `uv run pytest tests/embodied_agent/agent/test_vision_service.py -q`：通过（随全量）。
- 全量 `uv run pytest tests/ -q`：2413 passed, 17 skipped（含四套 pack4 照片回归、
  GPU 渲染契约、GUI/标定/agent 域）。

## 遗留与后续

- `vision/vm/`（VM 检测退役）与 agent 侧观察链路归 W1b 及后续批次，本批未触碰。
- detector quality 目前无消费方（多目/分类层消费在 #1333 后续批次接入）。
