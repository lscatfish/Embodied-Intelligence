# 2026-09-30 task2_verify 零 src 改造全绿 + src 回退裁决

## 用户裁决（本日）

1. **验证工作禁止改动生产代码**：`src/` 内一切修改（含探针）不允许。
2. `7f00d382`（PR #1961 合并点）之后的 src 改动全部回退。

## src 回退（b86295f5）

- 撤销四提交及其伴随测试：b9a8e6bf（注入式命令端点）、0e7d413e（去闸）、
  e12421df（EMBODIED_RUNTIME_CONFIG）、09aacc3a（colors 跟随 runtime 根）。
- 方式：`git checkout 7f00d38 -- src/ tests/` 原子恢复 + 删
  `test_orchestrator_direct.py`（同生共死），新增反向提交不改历史。
- 基线：全量 2848 passed / 5 skipped（唯 5 失败为注入特性专属测试，随删），
  留档 `test-runs/revert-src-baseline.md`。

## 零 src 黑盒链路（f7520020）——s0 全绿 6/6

| 环节 | 7f00d38 生产现状 | 驱动适配 |
| --- | --- | --- |
| 任务驱动 | `POST /api/text_command` → 意图判断 → task2 → 卡拍照 → AI 解析 → 执行 | 驱动内 OpenAI 协议本地替身（:18100），意图恒 task2 / 卡方向恒正立 / 卡解析按场景表返回既定 JSON——AI 输出钉死、链路全真 |
| runtime 配置 | 生产只读根目录 `runtime_config`（cwd 相对） | run 前整包快照 + 切仿真口径（sim_runtime_0927，switch_runtime.py sim 同文件面），run 后整包恢复 |
| 颜色档案 | COLOR_CALIB_DIR 恒根目录 | 采样退役（sim 口径基线即黑盒渲染既绿口径） |
| 相机模型 | 相对路径恒根目录 | 同上随根切换；sim_runtime 模型 XY 偏差离线实测 (−1.3,+2.4)mm（`probe_model_offset.py` 可复现） |

### 最后一厘米的真相（selfcheck 吸不上 → 首次打通）

- 失败表象：预旋后杠杆 0.044 < 0.3（块没跟手转，α=99.6° → β=102.0°）。
- 根因：**locate 的锚定对心（#1942）用上一代模型解算块心重贴锚**——上一代
  是实机恢复模型，对黑盒世界 +45mm 常量偏；新模型世界系锚在重贴点，
  完美自洽地继承 +45mm。selfcheck 抓取窗口 ±10.5mm（30mm 边/2 − 4.5mm 嘴
  半径）→ 抓空 → e 永不可解 → 任务 pick 全偏 45mm（PickTarget 探针实证：
  目标 (0.4138,−0.0262) vs 红块真值 (0.3688,−0.0319)）。
- 破局：sim_runtime_0927（实机数据 z 平移生成）模型对黑盒世界 XY 只差毫米
  级 → locate 重锚落点即准 → 新模型 e₀≈mm 级 → selfcheck 抓得住 → e 反解
  修正闭环。**`[calib] selfcheck ✓ passed=True` 黑盒首见**。
- 佐证档案：run `blackbox_s0_baseline_20260930_213730`（report 6/6，
  `test-runs/blackbox-s0-run-zerosrc.md`）。

### 现场资产保护

- run 前快照/run 后恢复根 runtime_config（整包 copytree）。
- 早前污染轮留在根目录的 camera_model.json（20:55:48 仿真档）已从比赛记录
  zip 恢复实机原档（calibrated_at 2026-09-28T11:43:54）；颜色主站位两档
  同步恢复、子站位实机未采保持缺省。

## 遗留

### 终局记分（17 场景，rig 断言口径；档：test-runs/blackbox-all-scenes-batch-zerosrc.md + blackbox-rerun-sampling.md）

| 族 | 场景 | 结果 |
| --- | --- | --- |
| 基线 | s0_baseline | ✅ 6/6 |
| 摆场 | rot_initial_plus90 / s1a_rot_before_mapping / s6_small_angle / s5_disambig | ✅ 4/4 全完成 |
| 步间 | drift_red_30mm / r2_source_partial | ✅ 全完成 |
| 步间 | tray_drift_80mm / drift_red_300mm | ✅ 诚实跳过（tray_not_found ∈ rig 诚实集合） |
| 毒化 | arch_block_broken（真毒化） | ✅ 4/6 + placement_failed/block_not_found 诚实 |
| 毒化 | arch_tray_broken（真毒化） | ✅ 6/6（默认阈值受控回退恢复，rig 合法结局） |
| cal | cal_skip_selfcheck（e≈0 分支） | ✅ 6/6（跳自检无代价口径） |
| finals | f1 + split×4 | ❌ 仿真保真缺口（见下） |

**12/17 绿**。判卷层（_SCENE_RULES）按 rig 断言同源逐场景定义诚实集合。

### finals 族 5 场红灯根因（仿真保真缺口，开 issue）

方块 v2 斑驳贴纸 vs 槽色块 v1 哑光（#1417 设计分叉）+ 目标侧采色结构性只能采槽
→ 复检用槽档案找同色块：真块漏检、空槽框成幽灵候选 → f1 复检误判 81mm（块
物理在位、引擎真值正确）。业务行为诚实无 bug；rig 通过系档案口径差异。
已开 #1970；cal 迁移缺口 #1971。

### rig 退役：条件未满足，推迟

- cal_bootstrap / cal_push_learn_selfcheck 未入黑盒：前者依赖首标无模型路径
  （locate 粗定位在贴锚上方把锚块挡在视野边缘，+25mm 偏移帧推出视野——与
  rig 世界/站位几何差异），后者依赖补偿会话编排（GUI 会话驱动器待建）
- cal_skip 的 e≠0 分支同因留 rig
- finals 5 场未绿前 rig 仍是该族唯一绿灯基准

### 现场资产核对

每 run 前后根 runtime_config 快照/恢复自动执行；散跑污染档已从比赛记录 zip
恢复实机原档（camera_model 2026-09-28T11:43 + 主站位颜色）。


## 追记（同日深夜）：17/17 全绿

用户裁决「构造 runtime 颜色档案让方块可识别」落地为三招（全部 tools/ 侧）：

1. **目标侧方块样本富集**：六色块临时搬到托盘旁 2×3 紧凑网格，经生产 sample
   链把方块外观样本并入 target_area_obs 档案（多样本=多匹配器或语义）——
   槽/块各开各窗，复检出双候选后位置先验择近真块 → f1 转绿
2. **口径切换补 observation_stations.json**：实机决赛档 target 子位为空，split
   族命题恰是 wide 子位补全 → 补切+断言 → mirror/hazard_red 转绿
3. **子站位 run 内重采 + 富集大写口径**：紫槽旧窗更新 → cross/purple 转绿

终态记分：**17/17 全绿**（14 全完成 + 2 诚实跳过 + 1 cal e≈0 分支）；
回归批 12 场零回退（blackbox-regression-final.md）。PR #1975。
