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

- 剩余 16 场景批量迁移（摆场/步间/毒化/finals/cal）进行中。
- cal_bootstrap / cal_push_learn_selfcheck 两 rig 场景未入 scene_layouts.json
  （标定流程编排型，需单独 dump 口径）。
- rig 影子装配退役待全部场景迁移绿后执行。
