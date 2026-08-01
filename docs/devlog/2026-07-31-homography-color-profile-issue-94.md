# 2026-07-31 九点标定接入颜色档案 + DetectionService 统一入口（issue #94）

> 对应 GitHub issue #94，分支 `fix/94-homography-use-color-profile`。
> 根因：九点标定 `homography_collect` 此前绕开颜色档案，直接以默认 HSV 阈值检测，导致已做颜色标定的观察位仍按默认阈值采点，框不准或漏检。

## 修改文件

**新增检测服务**
- `src/embodied_agent/vision/opencv/detection_service.py`（新）：
  - `DetectionService`：色块检测统一入口，构造注入 `ColorDetector` / `ColorProfileStore`。
  - `SearchPolicy` 枚举显式定义三条策略：
    - `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值。
    - `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重。
    - `DEFAULT_ONLY`：仅默认阈值。
  - 公共方法 `detect(image, color, waypoint, *, policy)` 返回 `(检出列表, 档案状态"calibrated"|"default")`。
  - `find_candidates(image, waypoint)` 自 `backend.py` 迁入，颜色标定页全 6 色扫描汇总候选。

**OpenCV 后端委托**
- `src/embodied_agent/vision/opencv/backend.py`：
  - 像素级检测（`_detect_sync` / `detect_pixels` / `find_candidates`）改为委托 `DetectionService`。
  - 工作检测策略固定为 `PROFILE_THEN_DEFAULT`。
  - 构造与 `load_all` 新增 `detection` 参数；未注入时按 `detector` / `color_profiles` 现场组合（测试兼容）。
  - `color_profiles` 属性委托给服务持有的共享实例。

**组合根单例接线**
- `src/embodied_agent/cli.py`：
  - `serve` 中创建 `DetectionService` 全局单例。
  - 注入 `OpenCVDetectBackend.load_all(..., detection=detection)` 与 `create_router(..., detection=detection)`。
  - `ColorProfileStore` 随之全局单例，标定页写盘与后端/GUI 检测缓存天然一致。

**GUI 九点标定采集**
- `src/embodied_agent/gui/routes.py`：
  - `create_router` 新增 `detection` 参数，未注入时现场创建。
  - `POST /api/calibration/homography/collect` 改走 `DetectionService.detect`：
    - OpenCV 模式策略 `PROFILE_THEN_DEFAULT`（修复 issue #94）。
    - VM 模式策略 `DEFAULT_ONLY`（颜色标定仅 OpenCV 模式可用，VM 下保持旧行为）。
  - 响应新增 `color_profile` 字段（`calibrated` | `default`）。
  - 日志带档案状态。
  - 检测失败报错按档案状态分案：
    - `calibrated` 未检出 → 引导到颜色标定页重采该观察位该颜色样本。
    - `default` 未检出 → 引导先做颜色标定。

**前端**
- `HomographyView.vue` 采集结果区小字展示档案状态。
- `locales/zh.json` / `en.json` 新增 `homography.profileCalibrated` / `homography.profileDefault`。

**测试**
- `tests/vision/test_detection_service.py`（新）：策略行为矩阵。
- `tests/vision/test_calibration_api.py`：新增 5 个九点标定采集用例。

**文档同步**
- `src/embodied_agent/vision/AGENTS.md`：文件地图收录 `detection_service.py`；补充三策略与调用方分配；补充 cli.py 单例接线。
- `src/embodied_agent/gui/AGENTS.md`：补充 `create_router` 的 `detection` 参数与 `homography_collect` 检测路径、响应字段、报错分案。
- `docs/design/03-vision.md`：在 OpenCV 检测流程中补入 `DetectionService` 与策略分配。
- `AGENTS.md`：代码分层中补入 `vision/opencv/detection_service.py`。

## 功能点

- 九点标定采集不再绕开颜色档案，有档案的观察位优先按档案检测，采点更准确。
- 检测策略显式化：调用方必须声明 `SearchPolicy`，杜绝"忘了注入颜色档案"的静默退化。
- 颜色标定页找候选使用 `UNION` 策略：旧档案失效时仍能靠默认阈值召回待重采的色块。
- `DetectionService` 全局单例 + 颜色档案存储全局共享，消除标定写盘与检测读取之间的缓存不一致。
- VM 模式九点标定守卫为 `DEFAULT_ONLY`，避免 VM 模式下误用 OpenCV 颜色档案。

## 评审发现与修复

- 初版实现曾在调用点默认使用 `PROFILE_THEN_DEFAULT`，未显式区分场景。评审后要求：
  - 工作检测、九点标定采集必须显式传 `PROFILE_THEN_DEFAULT`。
  - 颜色标定找候选必须显式走 `UNION`（`find_candidates` 内部已固定）。
  - VM 模式九点标定必须显式走 `DEFAULT_ONLY`，并在路由层用 `config.vision_backend` 守卫。
- 以上三点已在 `backend.py`、routes 的 `homography_collect` 与 `find_candidates` 中落实。

## 附带工作

- issue #90（"openCV的backend和vm的client有相同的图片读取函数latest image"）经评估关闭：两处 `_latest_image` 逻辑相似但空结果语义刻意不同——`VmClient` 轮询等新图期间目录为空是正常中间态（返回空串），`OpenCVDetectBackend` 拿不到图必须显式失败（抛 `FileNotFoundError`）；对仅两处调用点提取共享函数收益微薄，保留现状，已在 issue 中说明原因。与本次改动无关联。

## 测试结果

- 新增 `tests/vision/test_detection_service.py` 策略矩阵通过。
- `tests/vision/test_calibration_api.py` 新增 5 个九点标定采集用例通过。
- 全量 `uv run pytest tests/` 与 `ruff check src/ tests/` 待当前分支 CI/本地跑完确认（本次为文档同步提交，未改代码）。
- 前端 `npm run build` 已通过（新增文案已入构建产物流程）。

## 遗留 / 下一步

- [ ] 真机验证：九点标定在已做颜色标定的观察位上按 `calibrated` 档案采点，未标定位回退 `default` 仍有明确提示。
- [ ] 光照批次迁移后，观察旧档案失效时 `homography_collect` 的报错引导是否足够清晰。
