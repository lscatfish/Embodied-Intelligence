# pack4_task2 — 管线测试集（回放式测试管线的事实来源）

> 来源 issue：#173（parent #168）。生成方式见下文，**不要手工改动本目录内容**。

## 来源

- 2026-08-01 11:35:49~11:43:29 真机运行（实测数据第 4 包 `pack4-recolor-success`；原始快照 `实测数据/extracted/pack4-recolor-success/` 已于 2026-08-04 废弃删除）：
  更换方块颜色并**重新色彩标定后任务 2 成功**的一次完整运行（6 个方块按序入托盘）。
- 该包是 4 个实测包中管线最全、逻辑最清晰的一组，作为回放基准。

## 内容

| 条目 | 说明 |
| --- | --- |
| `photos/` | 精剪照片 55 张（LFS）。口径：时间线上**有点位归属**的全部业务照片（task_card_obs / source_area_* / target_area_*）；启动期 2 张色彩标定采样照（无点位）不入集 |
| `timeline.json` | 回放脚本/索引：2299 条日志事件（JSONL 原样）+ 照片 ↔ CAPTURE ↔ 点位关联 + 空洞报告（本包 0 空洞） |
| `waypoints.json` | 当次运行的 11 个点位 |
| `calibration/` | 当次标定：colors/（11:36、11:38 重标定的两份）+ homography/（source_area_obs、tray_floor、tray_block_top） |

## 使用

- 冒烟服务（#174 起）按 `timeline.json` 的事件序喂照片：CAPTURE 事件 → `photos/<filename>`；
- 完整性由 `tests/embodied_agent/replay/test_pack4_dataset.py` 守护（索引引用的照片必须全部存在）。

## 重新生成

原始实测快照（`实测数据/extracted/pack4-recolor-success/`）已于 2026-08-04 废弃删除，本仓库不再具备重新生成条件；
`timeline.json` 以本目录入库版本为准（完整性由 `tests/embodied_agent/replay/test_pack4_dataset.py` 守护）。
