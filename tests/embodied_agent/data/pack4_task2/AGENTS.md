# tests/embodied_agent/data/pack4_task2/ — 检测回归基准照片集

来源 issue：#173（parent #168）。**不要手工改动本目录内容**——真机照片与颜色档案是
和站位/标定语义无关的像素资产，回归测试的基线事实源。

## 现状（#573/#590）

本目录只服务**视觉检测回归**。回放用途已随 #573 退役——`timeline.json`、
`waypoints.json`、旧三层 homography 标定（`calibration/homography/`）与回放测试套件
（conftest + 4 个测试文件，#681 删除）均已不在本目录，不再驱动 e2e 回放。

本目录为唯一入库事实源（原始快照 `实测数据/extracted/pack4-recolor-success/` 已废弃删除）。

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
