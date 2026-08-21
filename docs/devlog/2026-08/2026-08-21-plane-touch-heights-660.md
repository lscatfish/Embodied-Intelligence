# 2026-08-21 高度全触摸化（issue #660/#661）

## 背景

现场三次平面标定块高 27.6/27.9/26.3mm（真值约 30mm）一路漂移；脚本验证：面积口径估高
对掩码面积 ±1% 漂移即 ∓1.67mm（印刷反锯齿渗色/光照日变化），且 anchor 轻贴/下压差
（+3.0mm）使整个 z 框架平移、抓取下压余量随之漂移（轻贴轮净下压只剩 1-2mm → 间歇
吸不到块）。用户拍板：高度全部改触摸（三层标定法的高度哲学），并纠正「槽有深度」的
误区——槽位印刷与托盘盘面同平面。

## 修改文件

### 生产代码

- `calibration/plane_session.py`：阶段 A/B 的存档来源从面积估高聚合改为触摸入账——
  新增 `touch()`（GETPOSE z 入账，z 比本阶段观察位低 anchor_min_drop_m 校验，issue #190
  同口径）；confirm_slots：盘面 = 触摸中位、块高 = anchor − 盘面（差分消吸盘压缩量）；
  confirm_table：台面 = 块顶触摸中位 − 块高；sanity/交叉校验均只警告不阻断；拍照
  （网格扫/点动+拍/原地拍）保留为可选交叉校验，逐帧逐色估高落日志（观测缺口补齐），
  与触摸中位偏差 >3mm 点名警告；无触摸样本确认显式报错（面积估高不再顶存档）。
- `vision/opencv/backend.py` + `vision/service.py`：新增 `block_height_m()` 运行期唯一
  块高读取点（anchor_touch_z − slot_floor_touch_z，未标定/VM 返回 None）。
- `agent/tasks/assembly_step.py` + `calibration/compensation_session.py`：抓放指令 z 换
  全触摸链——抓取 z = 台面触摸 + 块高 − grip_press_m；放置 z = 盘面触摸 + 块高。
  面积估高仅余后端 XY 求交假定平面用途。VM 后端（无存档）z 语义不变。
- `gui/api/homography.py`：`POST /api/calibration/plane/touch` 端点。

### 前端

- `HomographyView.vue` 平面卡：「记录触摸」主按钮（随阶段换文案）+ 触摸计数；
  拍照/网格扫降级为交叉校验；阶段 B 计数改触摸计数；api.js + 双语案；dist 重建。

### 测试

- `test_plane_session.py`：8 个用例改触摸流（中位/精确断言收紧到 1e-9、sanity 文案
  「台面高于盘面」、无触摸显式报错、网格游标回归保持）+ 新增 3 例（触摸 z 窗口校验 /
  交叉校验偏差点名 / REST 全链路改触摸）；
- `test_camera_model_store.py`：后端 `block_height_m` 读取测试（含存档缺省 None）；
- 消费方 fake 补 `block_height_m`（compensation_session / assembly_step_order /
  board_follow / visual_search）；`test_pick_place_height_semantics_with_table_archive`
  改触摸链断言；路由契约加 plane/touch。

### 文档

- 任务二文档「接触高度与全触摸链 Z」段改写（含「槽无深度」纠正）；
  calibration/gui/vision AGENTS.md 同步。

## 测试结果

- 全量 1822 passed / 5 skipped；ruff check/format 通过；前端 dist 重建。

## 遗留

- `estimate_plane_touch_z` 保留为后端 XY 求交与交叉校验用途（不再进指令 z）；
  若长期无消费方可再评估退役。
- 验收路径：重标定（anchor 轻贴 + 盘面/块顶触摸）→ 块高应回 30±1mm；抓放 z 全触摸链
  后下压量 grip_press_m 需按轻贴基准重新标定一次。
