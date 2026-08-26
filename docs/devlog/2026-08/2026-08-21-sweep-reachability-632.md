# 扫点可达性预检：anchor 后硬闸 + 观察位保存软警告（issue #632）

日期：2026-08-21　分支：`fix/sweep-reachability-632`（基于 building）

## 背景

2026-08-21 00:49 现场：多高度九点标定（#590）档 1/2 各 9 点成功，档 3 首点
(-0.6408,-0.3298,0.5403) 必现 IK_FAIL（42 次），操作员被迫取消。诊断确认：
该点距基座 0.9007m，超 AUBO-i5 工作半径 0.8865m（仓库既有事实
`simulator/world/world.py::WORK_RADIUS`，真机越界即控制器 IK 拒绝）；档位步长按
距离比例放大（系数 ≈1.289）+ z 抬高 10cm 把 grid3x3 最远角推出半径。扫点目标
生成原无可达性预检，越界点要到真机才被发现。

## 修改文件

- `src/robot_protocol/limits.py`（新增）：`AUBO_I5_WORK_RADIUS_M = 0.8865`
  常量单一实现地（纯值，ADR 0017 归属地）
- `src/simulator/world/world.py`：`WORK_RADIUS` 改为复用上述常量
- `src/embodied_agent/calibration/sweep_reachability.py`（新增）：可达性判定
  纯函数——`parse_tier_raises`（档位配置解析，自会话迁出）、`tier_step_m`
  （步长放大公式唯一实现地，会话方法委托）、`find_unreachable`（逐点判定，
  半径 − 10mm 余量）、`max_grid_step_mm`（二分求最大可用步长）、
  `describe_gate_failure`/`describe_save_warning`（硬闸/软警告文案）
- `src/embodied_agent/calibration/homography_sweep.py`：anchor 确认后硬闸——
  越界抛 `HomographySessionError`（报错附最大可用步长与三条出路），phase 停在
  anchor、臂留在块顶；重示教观察位后直接重新 anchor 即恢复（会话不废）。
  `_tier_raises`/`tier_step_m` 改为委托纯函数，对外签名与语义不变
- `src/embodied_agent/gui/api/zones.py`：`POST /api/zones/save` 对标定观察位
  （source/target_area_obs）响应新增 `warning` 字段——anchor 未知按估计值判定
  （平面存档槽底 + 块边长，缺档退观察位下方 0.35m），软警告不阻断保存；
  路由签名新增 `config`/`camera_model_store` 注入（`router.py` 装配同步）
- `src/embodied_agent/gui/frontend/src/views/CalibrationView.vue`：`onSaveZone`
  对响应 `warning` 以 toast 展示
- 文档同 commit：根 `AGENTS.md`（robot_protocol 行补常量）、
  `calibration/AGENTS.md`（sweep_reachability 文件条目 + homography_sweep 硬闸）、
  `gui/AGENTS.md`（zones/save warning 字段 + anchor 硬闸）、
  `simulator/AGENTS.md`（工作半径常量来源）

## 测试

- 新增 `tests/embodied_agent/vision/test_sweep_reachability.py`：现场几何红灯
  回归（恰好档 3 点 1/点 4 越界，最远 0.9007m）、最大步长 ≈22.6mm 自洽、
  重示教后绿灯、配置解析与文案
- `test_homography_sweep.py`：新增 anchor 硬闸测试（越界报错→重示教→直接
  重 anchor 恢复）；测试场景观察位从 testkit 缺省 (0.30,-0.25,0.60) 挪至
  (0.20,-0.15,0.50)（半径内支撑 150mm 网格 × 3 档，原几何高档角点 0.92~0.98m
  本就物理不可达，fake 臂来者不拒从未暴露）；`FakeWaypoints` 支持注入映射
- `test_calibration_api.py`：同源场景观察位同步调整
- `test_routes.py`：zones/save 三例——现场几何返回警告、安全几何无警告、
  非标定观察位跳过
- 全量：`uv run pytest tests/ -q` → 1765 passed, 19 skipped；ruff check 全绿

## 遗留 / 下一步

- 保存时软警告的 anchor 估计在首次标定前（无平面存档）用固定 0.35m 落差
  启发式；若现场落差差异大，警告可能偏松/偏严（仅软警告，anchor 硬闸兜底精确）
- 现场绕过（改配置即可）：`camera_tier_raises_m="0.0,0.05,0.07"` 或把
  target_area_obs 往基座方向重示教 ≥4cm；硬闸上线后报错会直接给出最大可用步长
