# 2026-08-23 九点标定自动步长全方向解算与块感知动态覆盖（issue #771）

## 背景

现场实锤：相机绕光轴 90° 安装（任意安装转角）下，九点标定自动步长按「列范数标量」
口径反算——假设法兰 X ↔ 图宽、法兰 Y ↔ 图高轴对齐，把 X 步按图宽配目标、实际落在
图高轴，周围点全部出画，标定无法收口。修复：步长自动反算改用完整 2×2 雅可比（保留
方向），覆盖半径改为「铺满不出画」块感知动态上界。决策全文见 issue #771 评论。

## 修改文件

- `src/embodied_agent/calibration/homography/locate.py`：`auto_grid_steps_mm` 签名从
  `(px_per_m_x, px_per_m_y, ...)` 改为 `(jacobian, *, image_size, max_index_x,
  max_index_y, block_extent_px=(0,0), cover_ratio=..., margin_ratio=...)`（接收完整
  2×2 雅可比，不再收列范数标量）；新增常量 `FRAME_MARGIN_RATIO`(0.02)；新增
  `_block_half_extents_px`（复检帧 corners_px → 块像素半宽）；有模型路径
  `_model_px_per_m` 删除、替换为 `_model_pixel_jacobian`（中心 ±100px 差分得世界/
  像素仿射再求逆，与粗定位 J 同构）。
- `tests/embodied_agent/calibration/test_homography_sweep.py`：新增 #771 测试段
  （轴对齐回归 / 旋转 90° 安装 / 任意斜装 37° 四角在框 / 块感知余量收紧 / 块过大
  显式报错 / 旋转安装端到端）；`FakeDetection` 增 `roll_deg`；既有
  `test_locate_auto_step_fills_frame` 改角点口径断言。
- `tests/embodied_agent/vision/camera_model_testkit.py`：`project`/`consistent_detection`
  两 oracle 新增 `roll_deg` 关键字参数（相机绕光轴安装转角，缺省 0 = 轴对齐，
  issue #771）。
- 文档：`src/embodied_agent/calibration/AGENTS.md`（locate.py / sweep.py 两条目同步）、
  `CONTEXT.md`（新增「相机安装转角」「铺满（扫点覆盖目标）」两术语）、本开发日志。

## 新增/变更功能点

1. **全方向步长解算**（issue #771 核心）：`auto_grid_steps_mm` 接收完整 2×2 雅可比
   （J[i][j] = 法兰沿 j 轴平移 1m 引起的像素第 i 分量变化），方向信息保留——相机
   安装转角任意（0°/90°/180°/斜装）均正确。解算：四角点最坏位移（两轴贡献同轴绝对
   值叠加）受两轴半径约束，优先取两约束同时贴满的精确解（像素覆盖面积最大、角点恰
   压余量边界）；约束近平行或精确解出负步长的退化情形，退为各轴理想步长等比收缩到
   四角不出框。
2. **块感知动态覆盖**：覆盖半径逐轴取「铺满不出画」动态上界 = min(理想覆盖
   `COVER_RADIUS_RATIO`(0.435)×图宽/高, 半图宽/高 − 块像素半宽 −
   `FRAME_MARGIN_RATIO`(0.02)×图宽余量)。块像素半宽由复检帧检测 `corners_px` 实测
   （基准档 = 最低档，对抬高档保守成立）；块过大（拍照过近）致余量后无可放半径 →
   显式 ValueError → 会话错误引导抬高出画，不静默放行。
3. **有模型路径统一**：`_model_pixel_jacobian` 中心 ±100px 差分得「世界/像素」仿射
   再求逆，与粗定位 J 同构（含方向）——两路径共用同一份全方向步长解算（同一功能
   禁止重复实现）。
4. **安装转角 oracle 参数**：`camera_model_testkit.project`/`consistent_detection`
   新增 `roll_deg` 关键字参数，为旋转安装测试提供独立投影真值（绕光轴旋转相机外参
   R 的 roll 复合）。
5. **旋转安装测试**：新增旋转 90° 端到端（修复前仅中间一列 3 点在画）、任意斜装
   37° 四角约束、轴对齐回归（#771 重构不破旧语义）、块感知余量与块过大报错共 6 项。

## 测试结果

- `tests/embodied_agent/calibration/test_homography_sweep.py`：**41/41 通过**。
- 全量 `uv run pytest tests/ -q`：**1933 passed + 1 项 simulator e2e 并行下偶发失败、
  单跑通过**（与本次改动无关，既有并行 flaky）。
- `ruff check tests/ src/` 零告警。

## 遗留问题

- 真机现场验收待做：绕光轴 90° 安装下走九点标定全流程，确认自动步长扫点九点全在画
  内且铺满，见 issue #771 验收标准第 1 条。
