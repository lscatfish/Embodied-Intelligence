# tests/embodied_agent/data/pack4_task2/ — 检测回归基准照片集

来源 issue：#173（parent #168）。**不要手工改动本目录内容**——真机照片与颜色档案是
和站位/标定语义无关的像素资产，回归测试的基线事实源。

## 现状（#573/#590，2026-08-20）

本包原是任务二全流程回放测试集。回放用途已随 #573 退役——`timeline.json`、
`waypoints.json`、旧三层 homography 标定（`calibration/homography/`）均已删除：
录制于旧站位语义与旧分层标定时代，不再驱动 e2e 回放。回放测试套件（conftest +
4 个测试文件）已随 #681 整体删除，回放管线待 #573 新数据包采集后按新架构重建。

保留部分只服务**视觉检测回归**。

## 文件词典

- `photos/` — 精剪真机照片 55 张（LFS）：更换方块颜色并重新色彩标定后任务 2 成功运行的全部业务照片
- `calibration/colors/source_area_obs.json` — 当次重标定的 source_area_obs 颜色档案
- `calibration/colors/target_area_obs.json` — 当次重标定的 target_area_obs 颜色档案

## 消费方

- `tests/embodied_agent/vision/test_pool_regression.py` — 托盘区检测回归
- `tests/embodied_agent/vision/test_full_image_regression.py` — 全图回归/颜色标定流程
- `tests/embodied_agent/vision/test_gamma_robustness.py` — Gamma 洗白交叉基线
- `tests/embodied_agent/vision/test_detect_all_equivalence.py` — detect_all 等价性
- `tests/embodied_agent/ai/test_ai_live.py` — 任务卡照片样例（LM Studio 在线门禁）

## 来源

2026-08-01 11:35:49~11:43:29 真机运行（实测数据第 4 包 `pack4-recolor-success`；
原始快照 `实测数据/extracted/pack4-recolor-success/` 已于 2026-08-04 废弃删除），
本目录为唯一入库事实源。
