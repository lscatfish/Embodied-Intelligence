# task2_verify — 任务二黑盒验证套件（生产双进程，src/ 零改动）

- 创建时间：2026-09-25（进程内 rig 形态）；2026-09-30 重生为黑盒形态并退役 rig（用户裁决）
- 贡献人：主代理（rig 退役、黑盒终态均用户裁决 2026-09-30）

## 这是什么

任务二的**全部验证**入口：spawn 生产双进程跑 task2——`embodied-sim` 三件套 +
`embodied-agent serve` 真组合根，任务驱动走生产入口 `POST /api/text_command`
→ 意图判断 → 任务二 → 任务卡拍照 → AI 卡解析 → 执行。AI 由驱动内本地替身
（OpenAI 协议，`AI_BASE_URL` 指向）按场景表返回既定结果——AI 的「智能」被
钉死，意图/拍照/解析/执行链全走生产真代码。**src/ 零改动**（生产树锚定
7f00d38，2026-09-30 用户裁决：验证工作禁止改动生产代码）。

断言读生产 evidence 报告（`data/evidence/report_task2_*.json`）；逐场景判卷
（rig 断言同源）：全部完成，或未完成步 reason 全落该场景诚实集合（不崩、
不误放）。

## 用法

```bash
uv run python tools/task2_verify/blackbox_driver.py --scene s0_baseline [--seed N] [--keep]
```

run 前自动：根 `runtime_config` 整包快照 + 切仿真口径（`data/sim_runtime_0927`
+ `observation_stations.json`）；run 后整包恢复——实机现场资产零污染。

## 自举链（每 run，全生产公开接口）

散摆基准世界 → FOV 对齐（_template 模型反算 48.30°）→ 采色（主/源/子站位）
→ 方块样本富集（六色块临时搬到托盘旁并入目标侧档案——槽/块各开各窗，#1970
口径层补丁）→ TCP 贴锚（青）→ 标定（start/locate/sweep/selfcheck/review/plane，
selfcheck e 反解）→ 场景摆场 + 步间裁判钩子 → text_command 注入 → 报告判卷。

## 场景注册表（scene_layouts.json，17 场景全绿）

摆场（rot/s1a/s6/s5）、步间（tray_drift_80mm/drift_red_30/300/r2）、毒化
（arch_block/arch_tray，档案文件级毒化注入）、cal（cal_skip e≈0 分支）、
finals（f1/split×4）。固化自 rig 场景函数的注入前世界终态 + 任务卡 + 裁判
动作；fixtures 黑盒只消费 `_template`（观察位姿 + FOV 反算源）与 `sim_layouts`，per-scene runtime/sim_profiles 为 rig 退役后的入库存档（2026-09-29 用户裁决入库，黑盒口径切换机制下不再读取）。

## 辅助工具

- `probe_model_offset.py`：离线模型偏移探针（模型 + 图 + 位姿 → 生产检测链算
  块位 vs 面板真值；sim_runtime 模型 XY 偏差 (−1.3,+2.4)mm 的复现工具）

## 历史

- 2026-09-25：e2e 自 pytest 迁出成进程内 rig（harness/scenarios/calibration_
  flow/main，约 2900 行）
- 2026-10-01：黑盒形态打通（17/17 绿，回归零回退）→ **rig 影子装配退役删除**
  （用户裁决：agent 服务原生覆盖放置/标定链；仅删进程内链 10 文件，per-scene
  fixtures 按入库裁决保留存档；cal 专项实验覆盖随退役放弃，#1971 关闭留痕）
