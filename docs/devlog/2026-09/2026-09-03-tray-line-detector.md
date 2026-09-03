# 2026-09-03 TrayLineDetector 托盘黑框线检测独立模块（#1333 W1c）

## 新增/变更功能点

- 新增 `src/embodied_agent/vision/opencv/tray_lines.py`（issue #1333 方案 §5 + grilling 3/7 决议 3）：
  - `SlotLineCandidate` 值对象：center_px / angle_deg（mod 90 规范 [−45,45)）/ line_quality / layer_count / spacing_px / occlusion_evidence / evidence；
  - `TrayLineDetector.detect_tray_line_candidates(image, color_candidates)`：颜色候选外扩邻域 ROI → 灰度自适应阈值（黑线前景）→ 挖除全部色块印刷区 → 闭运算 → HoughLinesP 线段 → 正交两组方向聚类 → 每组法向偏移聚簇 + PCA 正交回归平行线 → 锚点层配对（层必须包含候选中心，防邻槽串扰）→ 两组层中线交点 = 槽中心；
  - line_quality = 层数因子 × 闭合度因子 × 拟合一致性因子（层中心离散/拟合角离散/正交残差 exp 衰减合成）；闭合度覆盖分子用簇内线段沿线投影区间并集长度（Hough 多缘线段长度加总会高估 3~4 倍）；
  - 遮挡语义：缺口/缺边不否决，降 quality 并写 occlusion_evidence（"closed"/"{side}_edge_partial"/"edge_segment_gap"）；
  - 纯像素域零依赖（无相机模型/无 I/O/无刚体拟合），mm 换算由上层消费 spacing_px；
- 新增 `tests/embodied_agent/vision/test_tray_lines.py`：合成图 oracle（正交无旋转/旋转 15°/中段缺口/整边缺失/空 ROI/同位去重）+ pack4 四张实体照片探索性冒烟（skipif 数据集守卫同 test_pool_regression 口径）；
- `src/embodied_agent/vision/AGENTS.md` 增 tray_lines.py 条目。

## 评估纪律（#1333）

所有常量是未校准管线参数（生产闸值待 #1351 实测）：不写死黑线数量、像素间距、遮挡比例；本模块输出只是辅助证据，调用方不得据其单独判定槽位占用。

## 测试结果

- `uv run ruff format` + `uv run ruff check src/ tests/` 全过；
- `uv run pytest tests/embodied_agent/vision/test_tray_lines.py -v`：11/11 通过；
- 既有 `test_pool_regression.py` 19/19 通过（零破坏）。

## 遗留问题 / 下一步

- 照片上 line_quality 普遍偏低（0.02~0.63）、layer_count 3~9 波动：实体印刷框线层数与 Hough 细分未校准，待 #1351 以带状态标注基线定生产闸值；
- 测试照片候选转换处保留 detect_all dict 分支（W1a 强类型合流后删除，已注释声明时限）。
