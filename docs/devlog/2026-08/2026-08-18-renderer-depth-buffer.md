# 2026-08-18 issue #494：渲染器遮挡判定改逐像素深度缓冲（修复法兰偏转姿态下渲染丢面）

## 背景

仿真渲染器此前用画家算法做遮挡判定：全部面片按平均深度从远到近排序依次绘制。
法兰垂直时各面片深度区间基本不交织，排序不出错；但法兰 RX/RY 偏转（离开垂直姿态）
后，台面/托盘板等大面片的深度范围与小面片（方块/任务卡/槽色块）的深度区间交织，
平均深度排序错序，后画的大面片把物理上在其前方的面片整块或局部涂盖——表现为拍照
图里色块/任务卡/板面部分或整块消失。issue #494 修复此问题。

## 修改文件

- `src/simulator/renderer.py`
- `tests_simulator/test_renderer.py`
- `src/simulator/AGENTS.md`（renderer.py 条目同步）

## 功能点

1. **遮挡判定改逐像素深度缓冲**：每个面片在其投影 bbox 内做 mask 填充 + 透视校正
   深度测试——平面点的 1/z 在图像坐标 (u,v) 上严格仿射，由面片四角点 lstsq 解出
   系数，逐像素与深度缓冲比较，更近者写入图像与深度缓冲。遮挡关系与面片绘制顺序
   无关，不再依赖平均深度排序。
2. **内部方法重组**：新增 `_draw_face`（单面片 bbox 内填充+深度测试绘制）、
   `_face_depth_map`（bbox 内 1/z 仿射深度图）、`_warp_texture_bbox`（任务卡贴图
   在 bbox 内的 warpPerspective）；删除旧 `_warp_texture`（画家算法时代的整图
   warp 路径）。
3. **不变语义**：近裁剪与背面剔除逻辑不变；种子化 ±2 噪声不变；确定性语义不变
   （同世界同种子 render_jpeg 逐字节一致）。

## 测试结果

- `uv run pytest tests_simulator/ -v`：全量 166 passed。
- 新增 2 个回归测试（修复前红、修复后绿）：
  - `test_tilted_flange_keeps_all_block_colors_visible`
  - `test_tilted_flange_keeps_task_card_visible`
- 复现回路（进程内 SimWorld + PinholeRenderer，法兰 tilt 0~25° 两场景）：修复前
  tilt ≥ 10° 逐档丢色，修复后全绿。

## 遗留问题 / 下一步

- 无。旧复现脚本已随 issue #494 评论归档
  （https://github.com/lscatfish/Embodied-Intelligence/issues/494#issuecomment-5324131154），
  未入库。
