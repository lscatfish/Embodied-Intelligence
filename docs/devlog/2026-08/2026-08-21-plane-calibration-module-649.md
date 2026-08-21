# 2026-08-21 标定会话拆分：相机模型模块 + 独立平面标定模块（issue #649）

## 背景

旧版「单会话一口气出模型+槽底+台面」（homography_sweep）有两大现场坑：
finish 一键连拍槽底帧无确认门；台面帧时标定块未挪下托盘会静默污染存档
（2026-08-21 仿真实锤偏高 9.9mm）。经 grilling 三轮共识（issue #649），
拆成两个独立标定模块。

## 修改文件

- `src/embodied_agent/calibration/camera_model_store.py` — `PlaneArchives` 两字段可空
  （模块 1 发布时平面未标定落 None）；`publish` 支持 `plane_archives=None` 缺省；
  新增 `update_plane_archives`（重写存档 + 新 revision_id + 重算 content_sha256/fingerprint
  + 通知一次，模型本身不变）。
- `src/embodied_agent/calibration/capture_utils.py` — 新增：两会话共享的拍照/检测原语
  （`capture_task_card` / `detect_frame` / `CaptureError`），防跨模块复制。
- `src/embodied_agent/calibration/homography_sweep.py` — 收口为纯模型会话：
  删除槽底帧自动拍摄段、`table_wait` 阶段、`table()`、`_estimate_plane_from_frame`；
  会话阶段机变为 anchor → sweep → review → finish 即发布（平面存档缺省）；
  删除 `start(table_waypoint=...)` 参数；`_capture`/`_detect_frame` 委托 capture_utils。
- `src/embodied_agent/calibration/plane_session.py` — 新增：`PlaneCalibrationService`
  平面标定会话（模块 2）。前置校验模块 1 已发布；阶段 A 槽底（三方式拍摄、
  按槽身份跨帧聚合中位数、同色多检不入账+警告、部分可见容忍、覆盖不足只警告
  不阻断）；阶段 B 台面（块顶中位数、块高 = anchor − 槽底、台面 = 块顶中位 − 块高、
  sanity 台面 ≥ 槽底−3mm 警告不阻断）；confirm_table → `store.update_plane_archives`
  写盘 + 热更新。每次拍摄经 `vision/opencv/backend.validate_observation_pose` 公开姿态守卫
  校验朝向（评审 J2 后补公开缝，不重复实现、不触达私有 API）。
- `src/embodied_agent/vision/opencv/backend.py` — 新增 `PlaneNotCalibratedError`；
  槽检测（`PLANE_SLOT_FLOOR`）遇存档 None（含空检帧）明确报「平面未标定，
  请先完成平面标定」，不静默用错平面；`plane=None` 逐检测估高路径不受影响。
- `src/embodied_agent/gui/api/homography.py` — 删除退役 `table` 端点；
  新增平面会话端点 start/capture/grid_sweep/jog/confirm_slots/confirm_table/cancel/status
  与 `GET /api/calibration/plane/jog_steps`；`/calibration/homography/status` 新增
  `plane_calibrated`、平面存档缺省时 `plane_archives=null`；finish 发布后释放 gate。
- `src/embodied_agent/gui/api/zones.py` — 标定观察位保存软警告：平面存档缺省时
  退观察位下方 0.35m 估计（对齐既有语义，防存档 None 崩）。
- 前端 `HomographyView.vue` / `api.js` / `locales/zh.json` / `locales/en.json` —
  标定页拆两张卡（相机模型卡到 finish 发布即止 + 平面标定卡阶段 A/B 指引、
  三种拍摄按钮、每槽入账计数表、警告列表、完成发布）；中英文案对称；
  `frontend/dist` 重建入库（#631）。
- 测试迁移/新增（详见「测试结果」）。
- 文档：`calibration/AGENTS.md`、`vision/AGENTS.md`（缺省语义）、`gui/AGENTS.md`
  （API 表 + 会话流程）、`docs/任务二全流程与误差修正体系.md` §3.1（会话拆两段）。

## 新增/变更的功能点

- 模块 1 finish 只求解 + 质量闸 + 直接发布相机模型（平面存档缺省）。
- 模块 2 平面标定会话：槽底/台面多拍聚合（中位数）、数据卫生（同色多检不入账 +
  警告）、覆盖不足/台面 sanity 只警告不阻断、前置校验「请先完成相机模型标定」。
- 运行时窗口期（模块 1 已发布、模块 2 未做）：槽检测明确业务错误。
- `store.update_plane_archives`：指纹变化一次，失效链触发一次（热更新沿 publish 既有机制）。

## 测试结果

- 全量 `uv run pytest tests/ -x -q` 全绿（详见交付验证）。
- 关键新增：`test_plane_session.py`（14 用例：前置校验/聚合中位数/部分可见/
  同色多检丢弃+警告/覆盖不足警告不阻断/零样本报错/台面 sanity 警告不阻断/
  网格扫/平移点动/朝向闸/取消不写盘）；`test_camera_model_store.py` 增
  publish 缺省 roundtrip / update_plane_archives 指纹变化+通知一次 / 未发布抛错；
  `test_service_opencv.py` 增存档缺省槽检测 `PlaneNotCalibratedError`；
  `test_calibration_api.py` 增平面 REST 全链路（start→capture→confirm_slots→
  confirm_table 写盘 + gate 释放 + status plane_calibrated）+ 前置校验 + 取消；
  `test_route_contract.py` 移除 table 端点、增平面端点集；
  `test_homography_frontend_contract.py` 增平面卡前后端契约。
- 迁移：`test_homography_sweep.py` 删槽底帧/台面帧专属测试（同生共死），
  finish 断言改为直接发布 + 存档缺省。

## 遗留问题或下一步计划

- 真机/仿真按验收路径走一遍：模块 1 发布 → 模块 2 多位置拍槽（含故意半移出视野
  只拍 4 槽）→ 槽底/台面存档精度不劣于单帧基线；台面帧块故意留托盘 → 警告出现
  但不阻断。
- 前端平面卡展示的最近一帧图像为原图（无逐色识别框叠加）；如需叠加可后续补
  per-color 像素证据字段。
