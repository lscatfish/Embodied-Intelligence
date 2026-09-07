# 2026-09-07 标定形状收敛：只保留每档 ≥8 点选项（issue #1820）

## 背景与决策

工包A（#1811）落地有效焦距估计后，finish 估计闸要求每档 ≥8 点（训练保 6 + 留出 ≥2），
但 start 形状闸仍为 6 点——用户选 6~7 点形状（如 grid2x3）会走完整流程才被 finish 拒收。
issue #1820 原建议是把 start 闸提到 8；本变更改为**直接把 <8 点形状从标定选项里删掉**：

- 后端形状注册表只保留每档 ≥8 点形状：`grid3x3`（9）/`ring8`（8）/`grid4x4`（16）
  + 参数化 `grid{列}x{行}`（列×行 ≥8）。
- `cross5`（5 点）删出注册表；`grid2x2`（4）/`grid2x3`（6）/`grid3x2`（6）在
  `resolve_shape` 即拒（LookupError → 400）。
- 平面标定（plane）共用形状注册表，随之也不再有 <8 点网格选项。
- 前端自定义行列加「乘积 ≥8」校验，下拉由 `/shapes` 接口自动收敛。

## 变更点

- `calibration/homography/grid_shapes.py`：删 `Cross5`；新增 `MIN_SHAPE_POINTS = 8`；
  `resolve_shape` 对 cols×rows < 8 的参数化网格抛错；文档字符串同步。
- `calibration/homography/sweep.py`：删 start 点数闸（#1042 收敛为注册表规则，已不可达），
  对角点契约闸（#1295）保留并更新注释。
- 前端 `HomographyView.vue`：`customGridDims` 计算属性（钳制 2~6 与 startShapeName 共用），
  `onHomoStart` 前置「乘积 ≥8」校验；`zh.json`/`en.json` 加 `gridMinPoints` 文案。
- 测试：删 `test_grid_shapes.py` 中 cross5/grid2x2/grid2x3 用例与 `test_plane_session.py`
  的 cross5 回归；`test_start_validations` 改为断言 resolve 层拒绝；`test_homography_intrinsics.py`
  的不可辨识用例改用 ring8 + exclude 构造（每档 6 点 confirmed）；前端补自定义网格 ≥8
  校验两例。
- 文档：九点指南与 correction-chain 形状列表同步。

## 测试结果

- `test_grid_shapes.py` + `test_homography_sweep.py` + `test_homography_intrinsics.py`：68 通过。
- `test_plane_session.py`：27 通过。
- 前端 vitest：92 通过（17 文件）。

## 遗留

- 无。历史 devlog（2026-09-02-grid-shape-finish）的「6 点最小合法」口径已被本变更推翻，
  以本记录为准。
