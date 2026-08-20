# pack4_task2 — 检测回归基准照片集

> 来源 issue：#173（parent #168）。**不要手工改动本目录内容**。

## 现状（#573/#590，2026-08-20）

本包原是任务二全流程回放测试集。回放用途已随 #573 退役——`timeline.json`、`waypoints.json`、
旧三层 homography 标定（`calibration/homography/`）均已删除：它们录制于旧站位语义与旧分层
标定时代，不再驱动 e2e 回放。回放管线骨架保留在 `tests/embodied_agent/replay/`（测试带缺
数据 skip 守卫），等 #573 新数据包采集后重写。

保留的部分只服务**视觉检测回归**——真机照片与颜色档案是和站位/标定语义无关的像素资产：

| 条目 | 说明 |
| --- | --- |
| `photos/` | 精剪真机照片 55 张（LFS）：更换方块颜色并重新色彩标定后任务 2 成功运行的全部业务照片 |
| `calibration/colors/` | 当次重标定的两份颜色档案（source_area_obs / target_area_obs） |

## 使用

- `tests/embodied_agent/vision/test_pool_regression.py`（托盘区检测回归）
- `tests/embodied_agent/vision/test_full_image_regression.py`（全图回归/颜色标定流程）
- `tests/embodied_agent/vision/test_gamma_robustness.py`（Gamma 洗白交叉基线）
- `tests/embodied_agent/vision/test_detect_all_equivalence.py`（detect_all 等价性）
- `tests/embodied_agent/ai/test_ai_live.py`（任务卡照片样例，LM Studio 在线门禁）

## 来源

2026-08-01 11:35:49~11:43:29 真机运行（实测数据第 4 包 `pack4-recolor-success`；原始快照
`实测数据/extracted/pack4-recolor-success/` 已于 2026-08-04 废弃删除），本目录为唯一入库事实源。
