# 2026-08-18 issue #499 大角度下工作台渲染丢失（近裁剪逐角裁剪）

## 背景

issue #499：法兰大角度倾斜时工作台（台面）渲染丢失，报告人怀疑「渲染的时候裁剪过度」。

## 复现

`repro_issue499.py`（仓库根，未入库）：法兰在默认拍照位绕基系 X 倾斜 0→90°，
统计台面像素数。修复前 45° 起台面像素归零——台面 ±0.6m 大四边形近端角点
相机系 z 转负（45° 时 -0.008），旧近裁剪「任一角点 < near_plane 整面剔除」
把整张台面抹掉，即「裁剪过度」。

## 修改文件

- `src/simulator/renderer.py`：新增 `_clip_to_near_plane`（Sutherland–Hodgman
  逐角裁剪，凸面片裁剪后仍为凸多边形；贴图纹理坐标随角点同分割比插值——
  多边形边在相机系与贴图源上同为直线）与 `_homography_from_points`（DLT+SVD
  超定单应）；render 主循环整面剔除改为逐角裁剪（裁剪后不足 3 角才丢弃）；
  `_warp_texture_bbox` 按裁剪后角点数选变换：四角精确单应 / 五角 SVD 超定单应
  （面片共面方程组相容）/ 三角仿射近似（细条区域差异亚像素级）。
- `src/simulator/camera.py`：NEAR_PLANE_M 注释同步逐角裁剪语义。
- `tests_simulator/test_renderer.py`：新增 3 个测试——裁剪单元测试（角点数/
  交点/纹理坐标插值）、整面过近裁空、45°/60° 大倾斜台面保留回归。
- `src/simulator/AGENTS.md`：renderer 条目同步。

## 验证结论

- 修复后台面像素：45° 71.1 万 / 60° 47.1 万 / 75° 15.9 万（修复前均为 0）。
- 90° 平视台面凹陷角 ≈34.7° > 垂直半视场 ≈23.4°，物理上不可见，非缺陷。
- 45°+ 时托盘板/任务卡投影 u>1280 整体在画幅外，属针孔视野正确结果；
  方块 45° 时 6/6 色块可见（60°+ 随托盘出画幅，同样物理正确）。
- 渲染图（`data/images/debug_issue499/tilt*.png`）留待用户人工目检。

## 测试结果

- `uv run pytest tests_simulator/`：169 passed（含新增 3 个）。
- `uv run ruff check src/simulator/ tests_simulator/`：通过；`ruff format` 已格式化。

## 遗留

- 贴图面片裁剪成三角时走仿射近似（细条区域内透视/仿射差异亚像素级，已注明）。
- repro_issue499.py 未入库（与 repro_issue494.py 同例）。
