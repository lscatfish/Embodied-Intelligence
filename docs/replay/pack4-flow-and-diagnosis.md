# 第 4 包业务流程与诊断（as-is 现状）

> 本文是 issue #183 的交付物《流程与诊断文档》。以**第 4 包**（`pack4-recolor-success`，2026-08-01 11:35:49~11:43:29，更换方块颜色并重新色彩标定后任务二成功运行）的业务流程为骨架，把 5 份诊断结论嵌入其发生的步骤。读者：后续做优化/重构的开发者。本文只描述现状是什么、问题在哪，怎么改见配套的《改进方案文档》。
>
> 事实来源：结构化时间线 `tests/data/pack4_task2/timeline.json`（原 `实测数据/extracted/pack4-recolor-success/timeline.json`，原始快照已于 2026-08-04 废弃删除）提取的关键事件流（`.scratch/reports/pack4-flow-skeleton.txt`）与 5 份诊断报告（`.scratch/reports/diag-178~182-*.md`）。所有代码行号以诊断报告为准。

## 1. 流程总览

| 阶段 | 时间窗 | 耗时 | 关键事件 | 对应诊断 |
|---|---|---|---|---|
| ① 启动与色彩标定 | 11:35:51 ~ 11:38:37 | ~166s | 语音服务未连接（文字指令仍可用）；Agent 主控启动；2 次任务卡拍照；两个观察位 6 色共 14 条色彩标定采样 | 颜色档案双路径（#182） |
| ② 唤醒与意图 | 11:38:37 ~ 11:38:56 | ~19s | 唤醒词检测 → ASR"开始执行任务二。" → AI 意图识别（10.2s）→ task2 → 播放 start_task2.wav（2.4s） | — |
| ③ 任务卡识别 | 11:38:56 ~ 11:39:08 | ~12s | task2_start → goto task_card_obs（4.4s）→ 拍照 → AI 解析装配指令（7.0s）→ 6 步 AssemblyTask | — |
| ④ 复述播报 | 11:39:08 ~ 11:39:30 | 22.6s | 复述 6 步装配指令的 TTS 播报，期间机械臂停在 task_card_obs 完全空闲 | 语音播报空闲（#180 问题 A） |
| ⑤ 3 点采样建图 | 11:39:30 ~ 11:40:51 | ~81s | 2 区域 × 6 色 × 3 采样位循环走位拍照取平均，12 个基准位置；含 12 步大摆动、12 步 0mm 空走、托盘区 36mm 密集小步幅 | 观测点间摆动（#178/#164）、托盘区小步幅（#179）、N 点标定起点（#181/#161） |
| ⑥ 6 步装配循环 | 11:40:51 ~ 11:43:26 | ~155s | 每步固定"拍物块→拍托盘→抓→放→复测"，6 步全部复测通过 | 拍摄路径先物块后托盘（#180 问题 B） |
| ⑦ 收尾 | 11:43:26 ~ 11:43:28 | ~2s | 播放 task_done.wav（1.4s），任务结束 | — |

## 2. 逐步流程

### 阶段① 启动与色彩标定（11:35:51 ~ 11:38:37）

**第 1 步 启动**：11:35:51 `speech connect_fail`（语音服务未连接 `http://127.0.0.1:8765`，文字指令仍可用），同刻 `Agent 主控启动`。

**第 2 步 色彩标定采样**（GUI 标定页操作，业务管线尚未进入任务）：

- 11:36:05 / 11:37:47 两次 `capture_task_card` 拍照（300ms / 292ms），为标定页找候选用图。
- 11:36:19~11:36:48 物块区观察位 `source_area_obs` 对 6 色（红橙紫绿蓝黄）各采样 1~2 次（第 2、3 个样本，面积 80k~92k px²）。
- 11:38:02~11:38:11 托盘区观察位 `target_area_obs` 对 6 色各采样 1 次（第 4~8 个样本，面积 72k~79k px²）。
- 共 14 条 `calibration/color_sample`，新样本与旧样本并存取并集写入 `data/calibration/colors/{waypoint}.json`。

> 诊断（#182，颜色标定疑问）：为什么标定流程"认识"颜色而业务管线"不认识"
>
> - **现象**：第 3 包（换贴纸未重标定）detect_blocks 绿/蓝/紫全部检出 `[]`，6 步搬运仅黄→蓝成功；而标定页在旧档案已失效时仍能自动找到候选。本包（第 4 包）重标定后六色全部检出、6 步全部成功。
> - **根因**：两条路径策略不同。标定页找候选用 **UNION**（档案∪默认宽阈值并集，`vision/opencv/detection_service.py:107-169`，入口 `gui/routes.py:1023`），靠与颜色无关的通用宽 HSV 带（`detector.py:13-23`）加低饱和洗白增强（`detector.py:84-87` → `lighting.py:26-37`）"找块"，真正的颜色认知发生在点选后 `sample_color_region` 实测入库那一刻（`color_profile.py:72-126`）。业务管线用 **PROFILE_THEN_DEFAULT**（`opencv/backend.py:281-288`）：只要档案存在就只按档案严格匹配，失配也绝不回退默认阈值（`detection_service.py:66-89`）；档案内三级兜底只放宽 S/V 和面积窗，**Hue 从头到尾不放宽**（`detector.py:97-128`，`:157-175`）。
> - **设计 vs 异常**：均为设计行为。反直觉点：若真的从未标定（无档案），业务回退默认阈值反而大概率能检出；失败根因是"**档案过期堵死默认兜底**"而非"未标定"（如紫色 Hue 从 123 漂到 162，三级兜底全失效）。
> - **建议要点**：见诊断报告与 issue #182。
> - 详见 `.scratch/reports/diag-182-color-profile.md`、issue #182。

### 阶段② 唤醒与意图（11:38:37 ~ 11:38:56）

**第 3 步 唤醒**：11:38:37 `wakeup` 唤醒词检测到，等待语音指令。

**第 4 步 语音识别与意图判断**：11:38:43 `asr_received` 识别文本"开始执行任务二。"；11:38:43→11:38:54 `ai recognize_intent`（10150ms）返回 `IntentResult(intent='task2', confidence=0.9)`；11:38:54 `agent intent` 意图判断 task2。

**第 5 步 开场播报**：11:38:54→11:38:56 `speech speak_file` 播放 `start_task2.wav`（2431ms），期间机械臂空闲 2.4s（与阶段④同属语音等待，见 #180）。

### 阶段③ 任务卡识别（11:38:56 ~ 11:39:08）

**第 6 步 走位拍任务卡**：11:38:56 `task2_start`，`goto_waypoint task_card_obs`（4382ms）→ 11:39:00 到达；11:39:00 `capture_task_card` 拍照（273ms）。

**第 7 步 AI 解析装配指令**：11:39:01→11:39:08 `ai parse_assembly`（7019ms）返回 `AssemblyResult`，含 6 步 `AssemblyTask`（橙→绿、绿→黄、红→紫、紫→红、黄→蓝、蓝→橙）。

### 阶段④ 复述播报（11:39:08 ~ 11:39:30）

**第 8 步 复述**：11:39:08 `agent recap` 生成复述文本"我将执行以下装配指令：第1步，把橙方块放到绿托盘上……"；11:39:08→11:39:30 `speech speak` 播报（**22577ms**）。播报完成后 11:39:30 才发出第一条建图运动指令。

> 诊断（#180 问题 A，语音播报期间机械臂空闲）
>
> - **现象**：复述播报 22.6s 期间机械臂停在 task_card_obs 完全空闲；加上开场 wav 的 2.4s，纯语音等待约 25s，占整个任务（11:38:56→11:43:29，约 273s）的 ~9%。
> - **根因**：复述是顺序阻塞的 await 链——`agent/tasks/assembly_task.py:80-81` 先 `await ctx.speech.speak(recap)` + `await ctx.speech.wait_for_tts_done()`，之后才进 `_initial_mapping()`。双重阻塞：① `speech/client.py:126-128` 的 `speak()` 只是 POST `/v1/tts`，但服务端 `speech/pc_service.py:318` 等播报真实播完才回 HTTP 响应；② `client.py:201` 的 `wait_for_tts_done()` 再等 WebSocket `tts.finished` 事件（按 request_id 精确匹配，`client.py:284`）。
> - **设计 vs 异常**：设计行为（任务书要求复述），但并行化空间确定——建图约 80s ≫ 复述 22.6s，可完全藏住。
> - **建议要点**：`assembly_task.py:78-86` 改为 `asyncio.create_task(ctx.speech.speak(recap))`（必须 create_task，服务端会把响应押到播完）→ 正常建图 → 进步骤循环前收口 await。风险：request_id 单槽竞态（`client.py:144`）、停止路径未 `cancel_speak`（`orchestrator.py:280-289`）、赛制合规需确认。
> - 详见 `.scratch/reports/diag-180-speech-path.md`、issue #180。

### 阶段⑤ 3 点采样建图（11:39:30 ~ 11:40:51）

**第 9 步 建图循环**：11:39:30 `mapping_start`。循环结构 = 2 个区域 × 6 色 × 3 采样位，逐站位 `goto_waypoint` + `detect_blocks`/`detect_trays`，取平均写入 `WorldState.mapped`：

- **源区采样（11:39:30~11:40:19）**：对红/橙/黄/绿/蓝/紫 6 轮，每轮 `source_area_obs`（~3.0s 移动）→ `source_area_left`（~3.0s）→ `source_area_right`（**0.15~0.35s**）。
- **目标区采样（11:40:19~11:40:51）**：同结构 6 轮 `target_area_obs` ↔ `target_area_left/right`，三站位彼此只差 ~3.6cm。
- 11:40:51 `mapping_done`「建图完成，12 个基准位置」，机械臂停在 `target_area_right`。

关键事实：`source_area_left/right`、`target_area_left/right` 四个采样位**从未示教**，`data/waypoints.json` 中坐标被存成与 home 完全相同（-0.643266, -0.208241, 0.440301），note 仍为"待示教"。

> 诊断（#178，原 #164，观测点间摆动）
>
> - **现象**：TTS 后机械臂在物块区/托盘区"观测点"间来回大摆动 5~6 次（实为源区 6 轮采样，每轮 obs↔left 真实行程约 0.34m）。
> - **根因**：触发门 `assembly_task.py:84-87`（`capture_positions == 3` 时走 `_initial_mapping()`，默认值在 `config.py:41`）；循环本体 `assembly_task.py:156-180` 对 2 区域 × ZH_TO_EN 全 6 色 × 3 采样位（`_SAMPLE_POSITIONS`，`:17-21`）逐格走位拍照。用户眼中的"托盘区观测点"实际是未示教采样位（=home，距 `target_area_obs` 仅 3.6cm）。更糟的是 home 位朝托盘侧，源区 6 色在 left/right 位拍到的"方块"实为同色托盘（样本与托盘坐标偏差仅 2~8mm），`B_*` 建图基准被 2/3 权重拉向托盘。
> - **设计 vs 异常**：设计功能的退化执行——3 点采样建图是刻意设计（给同色消歧提供基准），但采样位未示教导致执行完全退化，属"无收益的有害行为"。本次任务每色仅 1 个候选，`_select` 的 hint 分支（`vision/service.py:385-391`）从未触发，故任务成功，但建图结论客观错误，属潜在风险。
> - **建议要点**：示教 4 个斜采样位或把 `capture_positions` 设为 1；`_initial_mapping` 加位姿去重守卫与"待示教"检测；只对任务实际涉及的颜色建图；同一样本组发散超阈值（如 5cm）丢弃该色建图并告警。
> - 详见 `.scratch/reports/diag-178-swing.md`、issue #178 / 原 #164。

> 诊断（#179，托盘区密集小步幅）
>
> - **现象**：托盘区出现密集小步幅移动——即建图片段（80.4s、37 次 goto、36 步位移）中托盘区 `obs ↔ left/right` 在 36.1mm 范围内高频往复（32 秒内 18 步）。
> - **根因**：与 #178 同一根因的目标区段表现。36 步位移中：12 步 **0.0mm**（left→right 两位点坐标完全相同，原地空走 147~351ms）、13 步 **36.1mm**（托盘区三站位往复）、12 步 **341.7mm**（物块区 obs↔left/right 大摆臂）。`BaseTask._goto_obs` 的"未示教回退"只在点位**不存在**（KeyError）时触发（`agent/tasks/base.py:26-32`），点位存在但坐标是占位值时不设防。附带问题：`_CALIB_OWNER`（`assembly_task.py:24-29`）让斜采样位复用主观察位 homography，从 34cm 外的 home 站位用 obs 位单应矩阵换算，这 2/3 权重的样本原理上不可靠。
> - **设计 vs 异常**：建图本身是设计行为，本次表现是"配置未就位 + 代码无退化保护"叠加出的无效运动；所谓"3 点平均"实为"1 个 obs 样本 + 2 个同站位重复样本"，精度收益基本为零却花费 80 秒。
> - **建议要点**：同 #178，另有：点位结构增加 `taught: bool` 字段（`robot/waypoint.py`）让占位与有效点位可区分；复用 `_CALIB_OWNER` homography 前校验站位与 owner 点位距离。若实现站位去重，单站位建图耗时可从 ~80s 降到 ~15s。
> - 详见 `.scratch/reports/diag-179-small-steps.md`、issue #179。

> 诊断（#181，原 #161，N 点标定起点）
>
> - **现象**：issue 点名的"N 点标定自动扫点不到物块正上方、拍到别区同色物"有两个同构载体——运行时的 3 点采样建图（本包即 #178/#179 的退化）与 GUI 九点标定自动扫点（不在本包运行窗口内，证据来自第 2 包 pack2，11:12:11~11:13:29 建图窗口：红托盘被当作红色物块拍到，`B_红` 均值相比真值偏移约 16cm，污染样本全部纳入平均仍报"建图成功"）。
> - **根因**：建图路径——`_initial_mapping`（`assembly_task.py:156-180`）采样位全是观察位类点位，设计上就没有"到物块正上方"环节，`:172-179` 样本无任何合理性校验；未示教点位以占位坐标"存在"，"未示教"只写在 note 文本里（`robot/waypoint.py:25-40,64-68`），`base.py:26-32` 回退静默失效。GUI 九点标定路径——`calibration/homography_sweep.py:206-253`（`start`）明确不移动机器人，anchor 完全依赖用户先手动示教；前端 `HomographyView.vue:441-442` 一次 `window.confirm` 后 start→anchor 自动连发；扫点网格以观察位 obs 为中心（`:291-295`）而非以物块为中心；`finish`（`:403`）只需 ≥4 对 confirmed 即求解保存。错误 anchor 下点对只整体平移、相对几何不变，重投影误差依然很小 → 低误差"成功"的错标定。
> - **设计 vs 异常**：两路径均为设计功能，但缺"未示教/误 anchor/样本溢出"校验，退化时静默产出受污染结果。
> - **建议要点**：采样位示教校验并降级为 obs 单点采样；建图样本合理性门；anchor 软件校验（拍照确认色块在视野中心 / z 明显低于观察位）；网格中心对齐 anchor；finish 质量门。
> - 详见 `.scratch/reports/diag-181-calib-start.md`、issue #181 / 原 #161。

### 阶段⑥ 6 步装配循环（11:40:51 ~ 11:43:26）

**第 10 步 装配主循环**：每步固定结构 `goto source_area_obs`（~3.0s）→ `find_block_detailed` 拍物块 → `goto target_area_obs`（~3.0s）→ `find_tray_detailed` 拍托盘 → `pick_at`（含 grip）→ `place_at`（含 release）→ `goto target_area_obs` → `confirm_placed` 复测拍照 → `placed 复测通过`。6 步全部一次成功：

| 步骤 | 指令 | pick_at | place_at | 复测（confirm_placed） | placed |
|---|---|---|---|---|---|
| 1 | 橙→绿 | 11:40:59→11:41:06（7251ms） | 11:41:06→11:41:13（6981ms） | 11:41:15→11:41:16（611ms） | 11:41:16 |
| 2 | 绿→黄 | 11:41:23→11:41:31（7961ms） | 11:41:31→11:41:39（7846ms） | 11:41:42（670ms） | 11:41:42 |
| 3 | 红→紫 | 11:41:50→11:41:57（7257ms） | 11:41:57→11:42:05（8146ms） | 11:42:07→11:42:08（788ms） | 11:42:08 |
| 4 | 紫→红 | 11:42:16→11:42:23（7543ms） | 11:42:23→11:42:30（6371ms） | 11:42:32→11:42:33（714ms） | 11:42:33 |
| 5 | 黄→蓝 | 11:42:40→11:42:48（7760ms） | 11:42:48→11:42:56（8356ms） | 11:42:59→11:43:00（692ms） | 11:43:00 |
| 6 | 蓝→橙 | 11:43:07→11:43:15（8053ms） | 11:43:15→11:43:23（7472ms） | 11:43:25→11:43:26（661ms） | 11:43:26 |

每步另含两次观察位走位拍照（source_area_obs ~2.9s + target_area_obs ~2.9s）与复测走位（~2.4s），grip/release 各约 0.7~0.9s。

> 诊断（#180 问题 B，拍摄路径先物块后托盘）
>
> - **现象**：每步复测后机械臂已在 `target_area_obs`，下一步却"离开→去物块区拍照→回托盘区拍照→再回物块区抓取"，每步多一次 target↔source 往返（~6s/步，第 2~6 步合计约 25~30s）。建图阶段同样是严格先物块区后托盘区（`_SAMPLE_POSITIONS` 字典按 B→T 插入序，`assembly_task.py:18-21,160`）。
> - **根因**：拍照顺序硬编码在单步循环 `agent/tasks/assembly_step.py:63-76`——63 行 `_goto_obs("source_area_obs")` → 64 行 `_locate_block`；75 行 `_goto_obs("target_area_obs")` → 76 行 `_locate_tray`；88-90 行 pick_at → place_at；96-98 行再回 `target_area_obs` 复测。
> - **设计 vs 异常**：设计行为，但顺序不优——两次拍照间无数据依赖（块坐标供 pick、盘坐标供 place，均在 pick 前就绪即可），交换顺序不改变任何语义；且循环末臂本就在 target 侧，换序后下一步"拍托盘"可原地完成。
> - **建议要点**：`assembly_step.py:63-90` 调整为"（臂在 target 侧时）先 `_locate_tray` → `_goto_obs("source_area_obs")` → `_locate_block` → 原地 pick_at → place_at → 复测不变"，6 步合计约省 25~30s（~10%）。风险：托盘坐标时效性变差约 10s、失败播报优先级变化（先报 TRAY_NOT_FOUND）、首步衔接依赖建图结束位置在 target 侧。
> - 详见 `.scratch/reports/diag-180-speech-path.md`、issue #180。

### 阶段⑦ 收尾（11:43:26 ~ 11:43:28）

**第 11 步 完成播报**：11:43:26 `speech speak_file` 播放 `task_done.wav`，11:43:28 完成（1420ms）。任务二全流程结束（约 11:43:29），6 步装配全部复测通过。

## 附录：数据索引

> 注：`实测数据/` 原始快照与 `.scratch/reports/` 诊断报告均为会话期产物，原始快照已于 2026-08-04 废弃删除；保留物为入库测试集 `tests/data/pack4_task2/`、`tests/data/pack2_task1/` 及本文档中的分析结论。

| 条目 | 路径 | 用途 |
|---|---|---|
| 实测包（原始快照，已废弃） | 原 `实测数据/extracted/pack4-recolor-success/`（`data/` 为运行时 `data/` 完整快照：logs、calibration、waypoints.json、real/ 照片等），2026-08-04 已删除；保留物 = `tests/data/pack4_task2/` | 一切分析的事实来源；第 4 包 = 换色重标定后任务二成功运行（11:35:49~11:43:29） |
| 结构化时间线 | `tests/data/pack4_task2/timeline.json`（2299 条日志事件 + 照片↔CAPTURE↔点位关联 + 空洞报告，由 `tools/replay_parser` 生成，很大勿全读；原始快照删除后以此入库版为准） | 流程骨架与诊断的时间线依据；本文关键事件流提取自它（中间产物 `.scratch/reports/pack4-flow-skeleton.txt`） |
| 诊断报告 | `.scratch/reports/diag-178-swing.md`、`diag-179-small-steps.md`、`diag-180-speech-path.md`、`diag-181-calib-start.md`、`diag-182-color-profile.md`（会话期产物，可能已清理） | 本文各"诊断"块的完整版（含逐次时间线、证据数据、完整建议清单） |
| 管线测试集 | `tests/data/pack4_task2/`（精剪照片 55 张 + timeline.json + waypoints.json + calibration/，入库，LFS；生成与口径见该目录 README） | 回放式测试管线的事实来源：冒烟服务按 timeline 事件序喂照片，完整性由 `tests/replay/test_pack4_dataset.py` 守护 |
| 对照包（已废弃） | 原 `实测数据/extracted/pack2-no-thinking/`（#181 的建图污染证据）、`实测数据/extracted/pack3-recolor-fail/`（#182 的过期档案失败证据），2026-08-04 已删除 | 跨包对比证据：同一根因在未重标定/未示教场景下的失败形态（结论以本文诊断块与 issue #181/#182 为留档） |
