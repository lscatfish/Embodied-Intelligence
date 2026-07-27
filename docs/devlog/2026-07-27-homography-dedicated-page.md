# 2026-07-27 九点标定独立页面 + 实时图像可视化

## 背景

九点标定（OpenCV Homography）原嵌在校核页面（CalibrationView）第四个面板，
缺少图像可视化反馈。本次为其单开独立页面，支持采集后显示相机图像 + Canvas
叠加检测框 + 像素/世界坐标 + 历史采集点表格 + 重投影误差。

对应 GitHub Issue：#55（后端）、#56（前端）。

## 修改文件

### 后端
- `src/embodied_agent/gui/routes.py`
  - `homography_collect`：返回值新增 `image_filename`（图片文件名）和 `detection`
    对象（含 `center_u`/`center_v`/`angle_deg`/`area`/`corners_px`/`color`）
  - `homography_confirm`：返回值新增 `world_xy`（确认时的机器人法兰坐标 mm）

### 前端
- `src/embodied_agent/gui/frontend/src/views/HomographyView.vue`（新增）
  - 独立页面，上图下控布局
  - 图像区：`<img>` + `<canvas>` 叠加层，前端 Canvas 绘制检测框/十字/标签
  - 控制区：waypoint 选择、颜色选择、操作按钮、进度条
  - 历史采集点表格：序号、像素坐标、世界坐标、状态
  - 标定结果：平均重投影误差 + 误差告警
- `src/embodied_agent/gui/frontend/src/router/index.js`
  - 新增路由 `/homography` → `HomographyView`
- `src/embodied_agent/gui/frontend/src/App.vue`
  - 导航栏新增「九点标定」入口（位于「校核」和「调试」之间）
- `src/embodied_agent/gui/frontend/src/locales/zh.json` + `en.json`
  - 新增 `app.nav.homography` 导航 key
  - 新增 `homography` 命名空间下全部页面文案
- `src/embodied_agent/gui/frontend/src/views/CalibrationView.vue`
  - 移除九点标定面板（模板 + data homo* 字段 + methods onHomo*/loadHomoStatus
    + mounted 中 loadHomoStatus 调用 + 样式 .homo-progress/.progress-bar/.progress-fill）
  - 其余三个面板（拍照区点位 / 识别测试 / 校核流程）完全不动

## 功能点

1. 采集后显示相机照片（复用 `GET /api/images/{filename}`，加 cache-busting）
2. Canvas 叠加绘制检测框（旋转矩形四角连线 + 半透明填充 + 中心十字 + 颜色标签）
3. 当前帧检测数据展示：像素坐标、面积、角度、颜色
4. 历史采集点表格：每点的像素坐标 + 世界坐标 + 状态（已确认/已跳过/待采集）
5. 标定完成后显示平均重投影误差，误差 > 3px 时告警

## 测试结果

- 后端：`uv run pytest tests/` → 393 passed, 8 skipped
- 视觉模块：`uv run pytest tests/vision/` → 56 passed, 2 skipped
- ruff lint：我修改的文件无错误（15 个预先存在的错误不涉及本次改动）
- 前端构建：`npm run build` 成功（99 modules transformed）

## 遗留问题 / 下一步

- 前端无自动化测试基础设施，HomographyView 的 Canvas 渲染正确性需手动验证
- 上机联调：需真实 VM CAPTURE + 机器人 GETPOSE 走完整 9 点流程验证
- spec 文档见 `docs/spec-homography-dedicated-page.md`
