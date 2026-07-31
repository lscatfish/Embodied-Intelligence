# 2026-08-01 九点标定扫点服务化重构 + N 点标定形状枚举（issue #127 / #128）

> 对应 GitHub issue #127、#128，分支 `feat/127-128-homography-n-point`。

## issue #127：扫点编排从 gui/routes.py 提取为服务对象

- `src/embodied_agent/calibration/homography_sweep.py`（新增）：`HomographySweepService` 标定扫点会话服务——编排网格 move_to → GETPOSE 实测 → 拍照 → DetectionService 检测 → 平移恒等式合成 → 状态机推进；会话状态 dataclass 化（`HomographySession` / `SweepRecord`）；`HomographySessionError`（detail + status_code）统一由路由转 HTTPException，保持 API 契约不变。
- `src/embodied_agent/gui/routes.py`：九点标定路由重构为参数校验 + 转发，不再持有会话状态与编排逻辑。
- `src/embodied_agent/calibration/grid_shapes.py`（新增）：`GridShape` 扫点网格形状对象体系——形状即对象，每种形状一个实现类，注册表（`GRID_SHAPES` + `resolve_shape`）按名解析；会话持有形状对象，`total_points`/`offsets` 全部走形状属性。API 契约不变（默认 grid3x3 行为与旧九点一致）。

## issue #128：N 点标定形状枚举

- `start` 请求体新增 `shape` 字段（网格形状注册名，默认 `grid3x3`）；形状集合：`grid3x3`（9点，默认）/`ring8`（8点去心）/`cross5`（十字5点）/`grid4x4`（16点）。
- 新端点 `GET /api/calibration/homography/shapes`：返回全部已注册形状（name/label/total_points），供前端建层表单下拉。
- 会话视图 session 新增 `shape` 字段（前端切页恢复显示用）；`total_points` 由形状推导。
- 前端：`frontend/src/api.js` 新增 shapes 端点封装与 start 的 shape 参数；`frontend/src/views/HomographyView.vue` 建层表单新增形状下拉；`locales/zh.json` / `en.json` 新增对应 i18n 文案。

## 真机数据集回归

- `tests/vision/test_calibration_dataset.py`（新增）：真机数据集 `calibration_20260731` 回归——8点/9点重放拟合 + 点3负样本检测回归。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/calibration/grid_shapes.py` | 新增：GridShape 形状对象体系 + 注册表（issue #127 提取 / issue #128 扩展点） |
| `src/embodied_agent/calibration/homography_sweep.py` | 新增：HomographySweepService 扫点会话服务 + 会话 dataclass（issue #127 从 gui/routes.py 提取） |
| `src/embodied_agent/gui/routes.py` | 九点标定路由重构为校验 + 转发；start 新增 shape 参数；新增 GET /api/calibration/homography/shapes 端点 |
| `src/embodied_agent/gui/frontend/src/api.js` | shapes 端点封装 + start 的 shape 参数 |
| `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` | 建层表单新增形状下拉 |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json` | 形状下拉相关 i18n 文案 |
| `tests/vision/test_grid_shapes.py` | 新增：形状对象体系测试 |
| `tests/vision/test_calibration_dataset.py` | 新增：真机数据集回归测试 |

## 测试结果

- 标定相关 78 项全绿（重构后）。
- `tests/vision/test_grid_shapes.py` 12 项全绿。
- `tests/vision/test_calibration_dataset.py` 4 项全绿。
- 前端 `npm run build` 通过。
- 全量测试 `uv run pytest tests/ -q`：745 passed, 8 skipped（36.69s）。

## 遗留 / 下一步

- [ ] 畸变纠正记债 issue #142：现链路不纠畸变，本期不动。
- 扫完后缺省 sweep 调用的报错文案是「点序号越界」而非「N 点已扫完」：原有问题（bounds 检查先于 review 检查），行为保持未改。

## code-review 后续（双轴审查修复）

### Standards 轴修复

- `start` 日志「网格 ±{step}mm」对 `grid4x4`（半整数偏移，实际 ±1.5 step）失实，改为形状无关表述「{N} 点，步长 {step}mm」。
- `SweepRecord` 提取 `confirm()` / `mark_skipped()` / `mark_excluded()` 方法，消除原 `sweep` 函数对记录内部字段的 Feature Envy。

### Spec 轴修复

- `cross5` 补全流程 `finish` 求解路径测试（`test_cross5_full_flow`），验证最易退化的形状也能走通单应拟合。
- issue #128 待做第 3 条「评估减点对条件数影响」已交付：数值实验采用 Hartley 归一化 DLT 条件数，200 次中位数结果——
  - `grid3x3` ≈ 82
  - `ring8` ≈ 89
  - `grid4x4` ≈ 94
  - `cross5` 中位数 ≈ 129，但 p95 ≈ 429（中轴三点共线近退化被噪声放大）
- 结论：`ring8` / `grid4x4` 可放心使用；`cross5` 可用，但步长别太小，且 `finish` 后优先看重投影误差而非仅看点数。

### 未处理的 judgement call（记录原因）

- 路由 5 个端点仍保留重复的 `try/except` 转换块：保持显式风格，便于逐端点核对 HTTP 契约，未抽象为装饰器。
- `start` 入参的六参 Data Clumps（waypoint/layer_name/color/grid_step_mm 等）：不在服务层与 HTTP 请求模型之间引入耦合，保持服务纯函数签名。
- `grid_shapes` 的 `total_points` / `offsets` 双源：有 `test_grid_shapes.py` 多项断言兜底，偏移长度与点数一致受测试约束。

### 数据集迁移

- `calibration_20260731` 已从 `data/test_sets/` 复制到 `tools/vm_smoke_server/data/smoke_images/testing-data/02`（git 跟踪，jpg 走 LFS），作为真机回归测试的固定落点。
- `testing-data/01` 未动：仍被 `test_full_image_regression.py` 和 `test_color_recognition_debug_smoke.py` 硬编码引用。
- `tests/vision/test_calibration_dataset.py` 已改指 `testing-data/02`。

### 测试结果更新

- 标定相关 59 项全绿（含新增 `cross5` 全流程）。
