# 2026-09-03 VM 颜色检测退役 + 观察采图入口（#1333 W1b+d）

## 变更一：VM 颜色检测退役（grilling 5/7 决议，符号级）

### 删除清单（逐符号）

- `src/embodied_agent/vision/vm/adapter.py`：`VmDetectAdapter` 整文件删除；`vm/__init__.py` 导出同步移除。
- `VmClient.detect_objects`（`vm/client.py`）；`DetectResult`（`vision/models.py`，无剩余消费方）。
- `VmProtocol.build_detect/parse_detect`（抽象方法 + `VmProtocolV2` 实现 + `_POINT_RE`）。
- `VisionService.detect_raw`；VisionService 全部 VM 检测分支：
  - `detect_blocks_multi` / `detect_trays_multi` 的 VM 逐色回退分支（改非 OpenCV 后端显式报错）；
  - `_find_detailed` 的非 OpenCV 旧路径（恒走带证据检测）；
  - `position_prior_colors` 的 VM 全色放行分支（只认本地颜色档案）；
  - `confirm_placed` 的 VM 旧口径（托盘色消失即成功——块色/期望槽位现必填，缺失抛错）；
  - `measure_placement` 的 VM 抛错分支改非 VM 表述。
- `vision_backend` 配置项彻底删除：`config.py` 字段与 `to_groups()` 条目、`VISION_BACKEND` env（BaseSettings extra=ignore，旧 .env 残留行自动忽略）、`config_committer._RESTART` 条目、`cli.py` 组合根检测分支（恒构造 `OpenCVDetectBackend.load_all`）、GUI 设置页下拉（ConfigPanel.vue + zh/en locale）、放置/补偿会话 precheck 的 `vision_backend` 条目、`gui/api/calibration.py` 的后端分支（恒走带证据路径）、`homography/capture_utils.detect_frame` 的 `vision_backend` 参数（恒 PROFILE_THEN_DEFAULT）。
- `cli.py` debug vm：`--region/--backend/--move` 选项与 `_convert_moves` 随冒烟服务采图化删除。
- `tools/vm_smoke_server`：颜色命令响应（`format_response`/Scene 结果机/移行解析/`--region/--backend`/moved 模式）删除；只保留 CAPTURE + 其余命令 ERROR 回执 + HTTP 图像池。

### 保留清单

- `VmClient`：CAPTURE/PING/图片目录轮询/拍照回执/连接生命周期（apply_config/set_image_dir）。
- `VmFrameSource`、`FrameSource` Protocol 与 `FRAME_SOURCE_FACTORIES`、`MvsFrameSource`、`vm/task_image.py`。
- `DetectBackend` Protocol 保留为测试注入缝；生产只构造 OpenCV。
- 采图侧互斥守卫保留并改文案：VM 采图客户端存在时选 `mvs` 拒绝（"VM 采图与 MVS SDK 互斥"）。

## 变更二：观察采图入口（方案 §4）

`VisionService` 新增：

- `capture_observation(*, site, stage, capture_pose, session_id, snapshot_revision) -> ObservationSnapshot`：唯一采图入口——移动归探索编排层，`capture_pose` 由调用方从实测位姿读入；FrameSource 采图落盘（image_path 即证据，不新造存储）→ 内部立即 `detect_observation`。
- `detect_observation(snapshot, *, site) -> ObservationSnapshot`：不再次采图——一次 imread 经 `DetectionService.detect_multi`（`ColorDetector.detect_all` 生产接线）跑色（含 `tray_area` 先验点六色槽档案色、否则九色，档案绑 waypoint）；托盘点槽线融合（`TrayLineDetector`，`SLOT_LINE_MATCH_TOLERANCE_PX=30px` 容差内取 direct_line + line_quality/angle_deg，否则 direct_color/None）；槽观测槽底平面解算、块点台面平面语义（`PlaneNotCalibratedError`/`CalibrationNotReadyError`/朝向闸沿用）；`blocks` 恒空（分类归 agent 域 assessment，探索层 `dataclasses.replace` 填充）。

新增 `OpenCVDetectBackend.detection` 只读属性（与既有 `color_profiles` 属性同款共享单例接缝）。

## 测试结果

- `uv run pytest tests/embodied_agent/vision/ -q`：316 passed（新增 `test_capture_observation.py` 4 例：九色/六色口径、槽线融合 direct_line/direct_color、不再次采图、朝向闸）。
- `uv run pytest tests/embodied_agent/agent/test_vision_service.py test_agent_flow.py tests/embodied_agent/vision/test_selection_evidence.py`：全绿（VmDetectAdapter 装配改写为 OpenCV 子类替身：`FakeEvidenceBackend`/`FakeAssemblyBackend`（find/measure 双语义状态机）/`FlowMultiview`）。
- `uv run pytest tests/embodied_agent/gui/ -q`：345 passed；`tests/embodied_agent/agent/ + calibration/`：835 passed。
- 前端 `npm test`（88 passed）+ `npm run build` 通过。
- `tools/vm_smoke_server` 自带 unittest：36 passed。
- 测试同批处置：删 `test_vm_adapter.py`、`test_confirm_placed_double_frame.py`（VM 旧口径，双帧语义由 `test_measure_placement.py` 锁定）、`test_precheck_rejects_vm_backend`、`test_sweep_vm_mode_ignores_profile`；vm 测试目录只留采图段；重连测试改 CAPTURE 验证。

## 遗留与偏离

- `tests/embodied_agent/e2e/test_task2_linked_flow.py::test_wakeup_asr_to_task2_done` 基线即红（placement_of 依赖 explorer 发布实例色登记，W2 过渡窗口），本批未触碰、经 git stash 在基线复验确认。
- `detect_observation` 按任务括注（site.candidate_roles 决定六/九色）增加 `site` 关键字参数——快照本身不携带角色先验，显式传 site 是唯一无状态方案；已在交付报告登记。
