# 2026-09-24 任务二复检门限实测重标 + 层判别退出失败判据

## 现场现象（用户报告）

1. 「明明黄方块是放好的，为什么还是报黄方块放错了？」
2. 「建图失败，然后黄色托盘位置又异常，他妈在哪儿兄弟？」
3. 「新方块明明是放上去的，为什么说脱离吸盘有问题？」

数据来源：`data/logs/20260924_222046.log`（两次整卡）与 `data/real/` 对应帧，
全部结论用生产后端在**原始帧**上复算得出（非估算）。

## 根因一：复检门限比实测散布还紧

第 3 步（黄→红）复检失败，`recheck_failed` 显示 expected (-556.2,351.2)mm /
measured (-553.9,351.6)mm、**distance 2.3mm（门 10mm）**——位置没问题，死在层判别
（`layer_unresolved`，reason「期望层边长超门」）。

用 `_polygon_edge_error_m` 原语在同一批帧上复算：

| 观测对象 | 帧/机位 | 四边边长 | 层判 RMS | 旧 1mm 闸 |
| --- | --- | --- | --- | --- |
| 同一块静止黄块 | 粗拍 22:28:37 | 30.2/29.1/30.1/29.2 mm | 0.60mm | 过 |
| 同一块静止黄块 | 精拍 22:28:38（离画面中心约 90mm）| 28.5/29.2/28.6/29.4 mm | **1.136mm** | **超** |
| 槽面印刷（同帧另一候选，按块顶评估）| 同上 | — | 2.46~2.77mm | 超 |

同一静止块的帧间/机位散布 0.52~1.14mm，而层间（S 与 S+H，差 29.5mm 高度）可区分度
只有 **9%（约 2.6mm）**——门限无论放宽到哪都同时吃掉区分度，**层判别作为失败判据不
可用**。当晚 `layer_unresolved` 复检失败 7 起，distance 全 ≤4.4mm。

同一 session `angle_out_of_tolerance` 停机 7 起，实测角差 2.71~4.20°，被 2° 门拦下
——门压在噪声量级上。

## 根因二：全板观测把「同色方块」当托盘（另开票 #1930）

第 6 步（绿→黄）触发板位姿跟随，`board_follow_abort（ambiguity，检出 6 槽）`。
复算同一帧的 6 槽观测，**3 槽错位**：红@橙托盘位（+82mm）= 放在橙托盘的红方块；
橙@蓝托盘位（-69,-180mm）= 放在蓝托盘的橙方块；蓝@紫托盘位（+81mm）= 放在紫托盘的
蓝方块；紫空检出。槽间距 74.7mm ⇒ 用户看到的「偏差 8cm」是**认错对象**，不是托盘移动。
根因：托盘检测按颜色找，分不出「槽位印刷」与「同色方块」；`_nearest_to_prior` 没有
身份校验。修法（离线实测判别量已就绪：印刷在 S 平面 RMS 0.07~0.36mm vs 方块 1.58mm）
落在 #1930，本次不实施。

## 根因三：恢复链/播报指向吸盘（根因一的连带）

复检判层失败 → 深查（携带检查）结论 `not_carried`（**块已正确脱离**）→ 但
`LANDING_EVIDENCE_FAILURES` 不含 layer_unresolved → 记 failed「去向不明」→
播报落兜底文案「方块放置异常，吸盘可能未释放，请检查」。块其实已就位（2.3mm）。

## 改动

- `vision/surface_geometry.py`：`SurfaceEvidencePolicy` 1mm/0.5mm → **1.8mm/0.3mm**
  （窗口 (1.14, 2.46) 取中）；`SurfaceMeasurePolicy.angle_tolerance_deg` 2° → **15°**
  （与位置门 10mm 同级）；`SurfaceMeasurement.failure` 去掉 `layer_unresolved`（五值→四值）。
- `vision/service.py`：`measure_block_on_surface` 不再据 assessment 记失败，改落
  `layer_diagnostic` 结构化诊断（期望层 RMS + 各替代层 RMS + reason）；位置门不再被
  「层已确认」前置（旧 `elif` 会让错层候选绕过位置门）。
- `agent/tasks/assembly/task.py`：深查触发集 → 仅 `not_detected`。
- `agent/tasks/assembly/recovery.py`：注释同步（层判别不再产生失败类别）。
- 文档：`docs/adr/0030-recheck-tolerance-no-halt.md` 追加「2026-09-24 夜修订」节；
  `vision/AGENTS.md`、`agent/AGENTS.md` 门限与词汇表同步。
- 测试迁移（锁旧语义的 5 例）：错层候选改为「只诊断不失败」+ 新增「错层且远离期望位
  由位置门拦下」；角门两例改为 15° 口径并新增「3° 级扭转放行」；注入 policy 例改为
  「改诊断结论不改失败判定」；sequence 同色复检例改用位置门类别。

## 测试结果

`uv run pytest tests/embodied_agent/vision/test_surface_service.py
tests/embodied_agent/vision/test_surface_geometry.py
tests/embodied_agent/vision/test_surface_detection.py
tests/embodied_agent/agent/test_board_follow.py
tests/embodied_agent/agent/test_assembly_sequence.py -q` → **92 passed**（改动前 4 例
锁旧语义失败，已按新契约迁移）。ruff check 全仓通过。

## 遗留与下一步

1. **#1930**：托盘候选剔「同色方块」（本次只定位 + 开票，未实施）——第 6 步中止的直接
   原因，实机仍会复现。
2. **同色块/托盘别名**：层判别退役后，若某步的块色与托盘色相同（现行步骤集恒不同色），
   块缺失时同色印刷在期望位上无法与块区分，位置门也不拦。步骤集出现同色对时需重新评估。
3. **待实机验证**：门限重标后重跑整卡，观察 `layer_diagnostic` 是否只在真错层时出现、
   复检是否不再产生假失败。

## 实机验证（2026-09-24 23:13 轮，`data/logs/20260924_231334.log`）

整卡 7 步全过（`task_done.wav` 播放 + 回 home），关键标记对照：

| 标记 | 22:20 轮（改前）| 23:13 轮（改后）|
| --- | --- | --- |
| `layer_unresolved` | 7 起 | 0 |
| `angle_out_of_tolerance` | 7 起 | 0 |
| `board_follow_abort` | 2 起（整步跳过）| 0 |
| `place_failed` / 播报「吸盘可能未释放」| 有 | 0 |
| `layer_diagnostic`（新诊断）| — | 0（1.8mm 门未误伤）|
| 步级结论 | 第 3、6 步 failed | 7 步全 `placed 完成` |

### 板跟随触发但成功重建（印证多米诺链判据）

23:15:23 `board_follow_resolve`：触发 ambiguity，全板观测重建成功
（M 平移 1.7mm / 旋转 -0.01°，低于显著性门槛 → 仅裁决候选、不写补偿）。

触发时刻全场仅 1~2 块已放，**块→托盘多米诺链未成型**，故三处槽位未被同色方块抢占、
几何自洽 → 重建成功。对照 22:20 轮：第 3 步假失败使黄方块未进已放置集 → 黄出 2 个未排除
候选（触发）+ 链条已长（3 槽被抢）→ ABORT。两轮对照支持「缺陷需链条 + 触发同时成立」。

### 新观察：足迹余量 1mm 同属过紧门（P2，待重标）

第 7 步（青→红，叠放）`recheck_failed failure=out_of_footprint`，中心距 2.7mm（门 10mm），
四角出界 >1mm（`footprint_margin_m = 0.001`）。上层块朝边偏 2~3mm 即出界 2~3mm，该千分门
对现场放置散布同样是「噪声量级门」。本轮由归中复测救回（`placed 青→红 完成（复测通过）`），
非设计兜底。下次与 1mm/2° 一并按实测重标。

### 新观察：多色托盘检测偶发 7.5~8.7s

`detect_trays_with_evidence` 7510ms / `detect_trays_multi` 8672ms，而单色检测正常
200~400ms，理论多色共用一次预处理（issue #1028）只应略慢。同段日志有 eai_box 心跳丢失
（CPU 争用嫌疑）。与本次改动无关，赛前若在意节拍另开票查。
