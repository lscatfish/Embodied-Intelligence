# Spec: 九点标定独立页面 + 实时图像可视化

> **编者按（2026-07-31）**：本文档为历史 spec。文中描述的 `collect`/`nudge`/`confirm`/`skip` 端点已被 issue #125 的 anchor/sweep/exclude 流程取代（`collect` 端点已删除），现行端点与流程见 `docs/design/08-gui.md` 与 `docs/devlog/2026-07/2026-07-31-nine-point-auto-sweep-issue-125.md`。

## Problem Statement

当前九点标定（OpenCV Homography）功能嵌套在「校核」页面（CalibrationView）的第四个面板中，存在以下问题：

1. **缺少视觉反馈**：用户点击「采集」后只能看到像素坐标数字，无法看到相机实际拍到的图像、检测框位置、色块是否完整在视野内。标定质量高度依赖操作者判断，但当前界面不提供判断依据。
2. **页面空间不足**：校核页面已有三个面板（拍照区点位 / 识别测试 / 校核流程），九点标定面板被压缩在底部，无法展示图像和详细数据。
3. **工作流割裂**：操作者需要同时看示教器（微调机械臂）和屏幕（确认检测），但当前界面上图像和坐标信息分离，增加认知负担。

## Solution

为九点标定开辟独立页面，采用「上图下控」布局：上方显示相机采集图像 + Canvas 叠加检测框/坐标标注，下方放置控制面板、当前帧数据、历史采集点表格和重投影误差报告。后端扩展采集接口，一次返回图像文件名、检测框四角坐标、面积、角度等完整数据。

## User Stories

### 页面与导航
1. As a 操作者, I want 导航栏有一个「九点标定」入口, so that 我可以直接进入标定页面而不必在校核页里翻找。
2. As a 操作者, I want 校核页面不再显示九点标定面板, so that 校核页面保持简洁，功能边界清晰。
3. As a 操作者, I want 新页面保留现有的 waypoint 选择（物块源区 / 托盘区）和颜色下拉选择, so that 操作习惯不被打破。

### 图像显示与检测可视化
4. As a 操作者, I want 每次点击「采集」后页面上显示本次拍摄的相机照片, so that 我能确认拍到了什么。
5. As a 操作者, I want 照片上叠加显示 OpenCV 检测到的色块旋转矩形框, so that 我能直观判断检测是否准确。
6. As a 操作者, I want 检测框上标注颜色名称和像素坐标, so that 我不需要额外读数字就能了解位置。
7. As a 操作者, I want 检测框中心画十字标记, so that 我能精确看到检测中心点在哪。

### 坐标数据展示
8. As a 操作者, I want 图像旁边显示当前帧的像素坐标 (u, v), so that 我能读到精确数值。
9. As a 操作者, I want 当前帧的色块面积和旋转角度也一并显示, so that 我能判断色块大小和姿态是否合理。
10. As a 操作者, I want 确认对齐后能看到对应的机器人法兰坐标 (X, Y, Z), so that 我能确认记录的世界坐标。

### 历史采集点管理
11. As a 操作者, I want 看到一个表格列出所有已采集的点（序号、像素坐标、机器人坐标、状态）, so that 我能回顾整个标定过程的数据。
12. As a 操作者, I want 能看到每个点的采集状态（已确认 / 已跳过 / 待采集）, so that 我知道哪些点还没完成。
13. As a 操作者, I want 看到当前标定进度（N/9）, so that 我知道还需要采集多少个点。

### 标定质量反馈
14. As a 操作者, I want 完成标定后看到总平均重投影误差, so that 我能判断标定质量是否可接受。
15. As a 操作者, I want 看到每个采集点的单独重投影误差, so that 我能定位误差最大的点并决定是否重做。
16. As a 操作者, I want 误差较大时收到醒目警告, so that 我不会带着坏标定去执行任务。

### 现有功能保留
17. As a 操作者, I want 校核页面的拍照区点位、识别测试、校核流程三个面板功能不变, so that 我现有的校核工作流不受影响。
18. As a 操作者, I want 固定偏移校核（CalibrationService）的工作流不变, so that 已验证的校核流程保持可靠。
19. As a 系统, I want Z 高度框架（HomographyModel height 字段、work_z 配置）不受影响, so that 多高度标定能力保持不变。
20. As a 操作者, I want 现有的开始标定 / 采集 / 确认 / 跳过 / 完成 / 删除标定等按钮功能保持一致, so that 操作逻辑不变只是展示增强。

## Implementation Decisions

### 架构决策
- **新建独立 Vue 页面组件** `HomographyView.vue`，不复用 CalibrationView 的代码，而是将九点标定相关逻辑迁移过去并增强。两个页面共享同一套 REST API。
- **上图下控布局**：页面分两个区域 —— 上方图像区（`<img>` + `<canvas>` 叠加层，固定宽高比），下方控制区（按钮、颜色选择、坐标数据、历史表格）。
- **前端 Canvas 叠加绘制**：后端传原图文件名，前端通过现有 `GET /api/images/{filename}` 加载图片，再用 Canvas 2D API 在上层画检测框、十字标记、坐标标签。不使用后端画图方案。

### 后端 API 变更
- **扩展 `POST /api/calibration/homography/collect` 的返回值**：
  - 现有字段保留：`ok`, `point_index`, `pixel_xy`, `hint`
  - 新增字段：
    - `image_filename` (string)：采集的图像文件名，前端通过 `GET /api/images/{image_filename}` 加载
    - `detection` (object)：检测详情，包含 `center_u`, `center_v`, `angle_deg`, `area`, `corners_px`（四角坐标数组）, `color` (string)
  - 数据来源：`ColorDetector.detect()` 已经返回了所有需要的字段，collect 端点只需透传
- **其他 homography 端点不变**：start / confirm / finish / delete / status 保持原样

### 前端组件结构
- **图像显示区**：
  - `<img>` 标签加载 `GET /api/images/{filename}`（加 cache-busting 时间戳）
  - `<canvas>` 绝对定位叠加在 img 上，尺寸与 img 一致
  - Canvas 绘制：旋转矩形（四角连线）、中心十字、颜色标签文字、像素坐标文字
- **控制面板**：从 CalibrationView 迁移所有 homography 相关的 data / methods，增强为：
  - 新增 `currentDetection` 对象存储当前帧检测详情
  - 新增 `history` 数组存储每个采集点的完整数据（pixel_xy, world_xy, detection, status）
  - 新增 `reprojectionErrors` 数组，finish 后存储每个点的误差

### 导航与路由
- **路由**：`/homography` → `HomographyView.vue`
- **导航栏**：在 App.vue 的 nav 中新增一个 `<router-link to="/homography">九点标定</router-link>`，位于「校核」和「调试」之间
- **i18n**：为导航链接和新页面所有文案添加中英文翻译 key

### 从 CalibrationView 移除的内容
- 模板：第 109-153 行的「九点标定（Homography）」面板
- data：`homoWaypoint`, `homoColor`, `homoStatus`, `homoActive`, `homoCollected`, `homoPixel`, `homoHint`
- methods：`loadHomoStatus`, `onHomoStart`, `onHomoCollect`, `onHomoConfirm`, `onHomoFinish`, `onHomoDelete`, `onHomoSkip`
- mounted 中的 `this.loadHomoStatus()` 调用
- 样式：`.homo-progress`, `.progress-bar`, `.progress-fill`

### 测试接缝
- **主要接缝**：`POST /api/calibration/homography/collect` 的返回值扩展。现有测试文件 `tests/vision/test_calibration_api.py` 已有 homography collect 的 mock 测试，需要扩展断言以验证新增字段。
- **次要接缝**：`ColorDetector.detect()` 的返回值已经被充分测试（`test_opencv_smoke.py` 等），无需额外测试。
- **前端**：不做 E2E 测试（项目无前端测试基础设施），通过手动验证。

## Testing Decisions

### 测试策略
- **只测外部行为**：测试 collect 端点的返回值结构，不测内部实现细节
- **复用现有 mock 模式**：`test_calibration_api.py` 已有完整的 GuiServer / context / vision mock 模式，新增测试沿用同样的 fixture

### 测试模块
- `tests/vision/test_calibration_api.py`：扩展 homography collect 测试，断言返回值包含 `image_filename` 和 `detection` 对象，且字段值正确
- 验证 `detection.corners_px` 是 4 个 (x, y) 元组的列表
- 验证 `image_filename` 是字符串且非空

### 不在本 spec 范围内测试
- 前端 Canvas 渲染正确性（无前端测试基础设施）
- HomographyModel 的标定精度（已有 `test_homography_calibration.py` 覆盖）

## Out of Scope

- **实时视频流**：不做 MJPEG/WebSocket 推帧。只在每次点击「采集」后显示静态图片。
- **后端画图**：不在后端用 OpenCV 画标注图。检测框绘制由前端 Canvas 完成。
- **标定向导 / 自动流程**：不改变标定步骤本身（仍需手动示教 + 确认）。
- **多高度标定 UI**：虽然 HomographyModel 支持 height 字段，但本次不做多高度切换 UI。
- **历史标定数据回放**：不显示之前完成的标定 session 的数据，只显示当前 session。
- **颜色阈值在线调整**：不在本页面提供 HSV 阈值编辑器。

## Further Notes

### 图片加载机制
- 复用现有 `GET /api/images/{filename}` 端点（已支持 ETag 缓存 + 304）
- 前端每次采集后用 `new Image()` 加载图片，URL 加 `?t={timestamp}` 防止浏览器缓存旧图
- 图片加载完成后设置 canvas 尺寸与图片一致，然后绘制检测框

### Canvas 叠加实现要点
- 图片容器使用 `position: relative`，img 和 canvas 都 `position: absolute`
- canvas 尺寸跟随 img 的渲染尺寸（不是自然尺寸），需要处理缩放比
- 检测框坐标是图片自然像素坐标，绘制时需乘以 `renderedWidth / naturalWidth` 缩放比

### 分支策略
- 在新分支 `feat/homography-dedicated-page` 上开发
- 不修改任何现有功能代码的行为，只做增量 + 迁移
