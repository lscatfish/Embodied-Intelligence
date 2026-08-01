# pack2_task1 — 管线测试集（任务 1 场景识别回放的事实来源）

> 来源 issue：#191（parent #168/#173）。生成方式见下文，**不要手工改动本目录内容**。

## 来源

- 实测数据第 2 包（`实测数据/extracted/pack2-no-thinking/`，2026-08-01 11:09:19~11:15:15）：
  同一次运行里**先跑任务 1 再跑任务 2**，本测试集只精剪**任务 1 时段**
  （11:10:56 语音唤醒"开始执行任务一" → 11:11:35 任务完成回原点）。
- 任务 1 = 场景识别：移动 scene_obs → 开灯拍任务卡 1 → AI analyze_scene → 语音播报场景描述 → 回原点。

## 内容

| 条目 | 说明 |
| --- | --- |
| `photos/` | 精剪照片 1 张（LFS）：任务 1 唯一一次 CAPTURE 的落地照片（scene_obs 点位的任务卡 1） |
| `timeline.json` | 回放脚本/索引：任务 1 时段 87 条日志事件（wakeup → go_home，下标已按裁剪后事件流重映射）+ 照片 ↔ CAPTURE ↔ 点位关联 + 空洞报告（本段 0 空洞） |
| `waypoints.json` | 当次运行的 11 个点位（任务 1 用到 scene_obs / home） |
| `calibration/` | 当次标定：colors/（2 份）+ homography/（source_area_obs、tray_floor、tray_block_top）。任务 1 不跑检测，随包保留以维持测试集四要素格局 |

## 使用

- 冒烟服务按 `timeline.json` 的事件序喂照片：CAPTURE 事件 → `photos/<filename>`（本集仅 1 次 CAPTURE）；
- 完整性由 `tests/replay/test_pack2_task1_dataset.py` 守护（索引引用的照片必须全部存在）；
- e2e 回放在 `tests/replay/test_e2e_replay_task1.py`。

## 重新生成

```bash
uv run python tools/replay_parser/main.py 实测数据/extracted/pack2-no-thinking/data -o 实测数据/extracted/pack2-no-thinking/timeline.json
# 然后裁剪事件流到任务 1 时段（原下标 526 wakeup ~ 612 go_home 完成），
# photos 取 capture_event_idx 落在时段内者，capture_event_idx/referenced_by 减去 526 重映射，
# 再按四要素格局复制 photos/calibration/waypoints.json（colors 排除 .bak）
```
