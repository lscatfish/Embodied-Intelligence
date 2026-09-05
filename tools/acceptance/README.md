# tools/acceptance — bj1-1 人工异常注入与 Debug 证据采集

创建时间：2026-09-05（issue #1403，sub(#1351)；上游规范票 #1341）。

## 一句话

固定 `bj1-1` 布局的人工异常注入与 debug 证据采集器：操作员经现有系统（GUI/语音）
启动正常任务，本工具只负责 **等待公开事件 → 注入所选异常一次 → 采集日志/图像/
快照/真值 → 生成 run.json / report.json**。不随机、不替操作员编排任务一/二、不调用
大模型、不把 simulator 真值注入 Agent、不进 pytest/CI。

## 文件地图与职责（#1341 合同，职责不合并）

| 文件 | 职责 |
| ---- | ---- |
| `final_debug_flow.py` | 人工确认入口（`run_manual_debug_flow` + CLI `python -m ...`） |
| `scenarios.py` | 固定 bj1-1 的九场景定义（触发点/注入参数/预期观察点/`load_fixed_layout`） |
| `fault_injectors.py` | 仿真面板公开 REST 注入（`inject_fault`；只改 simulator 世界状态） |
| `state_waiter.py` | 公开事件等待（`StateWaiter`：Agent 日志 tail + 面板视图谓词，零私有访问） |
| `evidence_collector.py` | 日志/图像/快照/真值收集（`collect_debug_evidence` + 采样器） |
| `report.py` | 结构化报告与退出码（`build_debug_report`/`write_report`） |
| `selfcheck.py` | 包内轻量自检（离线干跑；`selfcheck：python -m tools.acceptance.selfcheck`） |

## 运行方式（仓库根，人工现场）

前置：仿真器已启动（`uv run embodied-sim`，默认面板 `http://127.0.0.1:8090`）、
Agent 服务已启动（`uv run embodied-agent serve`，日志/证据在仓库根 `data/`）、
布局存档 `data/sim_layouts/bj1-1/` 就位（缺失时脚本清晰报错退出，不静默回退）。

```bash
uv run python -m tools.acceptance.final_debug_flow \
  --layout bj1-1 \
  --scenario move_tray_during_travel \
  --output-dir data/acceptance/<run-id> \
  --confirm-manual-run
```

`--output-dir` 可省略：自动生成 `data/acceptance/<UTC时间戳>_<场景名>/`。

## 场景表（九场景,均以 bj1-1 为初始态;参数随报告记录）

| 场景 | 适用任务 | 触发公开事件（绑定,非固定 sleep） | 注入动作 |
| ---- | ------- | -------------------------------- | -------- |
| `move_tray_during_travel` | 任务二 | `pick_place` 日志 → 吸起(panel) → 法兰离开源区(panel) | 托盘平移+旋转 |
| `move_block_during_multiview` | 任务二 | `recap` 日志 → 源区释放态(panel) | 蓝色块拖出源区 |
| `move_tray_and_block` | 任务二 | 同 `move_tray_during_travel` | 托盘平移 + 紫色块换位 |
| `hide_block_temporarily` | 任务二 | `recap` → 源区释放态 | 蓝色块移出（观察后回移恢复） |
| `drop_block_during_carry` | 任务二 | `pick_place` → 吸起 → 离开源区 | 在途 release（掉落语义） |
| `fail_one_capture` | 任务一/二 | `task1_start`/`task2_start` 日志 | 置位一次采图失败（下一次 CAPTURE 回 FAILED） |
| `make_same_color_ambiguous` | 任务二 | `recap` → 源区释放态 | 红色块放红色槽槽心旁 8mm（同色双候选歧义） |
| `occlude_target_slot` | 任务二 | `recap` → 源区释放态 | 蓝色块放黄色槽（遮挡槽色） |
| `occupy_all_slots` | 任务二 | `recap` → 源区释放态 | 六块全部放入同名色槽 |

注意：多目建档窗口无独立日志（`recap` 后、`pick_place` 前的释放态窗口为公开近似点）；
`step_skipped`/`step_completed` 等 TaskActivity 事件只进 GUI Socket.IO、不落日志文件,
跳过原因需人工对照 GUI 流水（报告已注明）。

`make_same_color_ambiguous` 与 #1339 §三.4 消歧链路的关系：单块布局无法复制第二块
同色块，本场景落点为「红槽槽心旁 8mm（槽线识别容差内、不贴槽线）」——当前帧同时
出现「槽线候选（符合几何）+ 偏移红块候选（不符合几何）」，命中 §三.4 第一分支
（槽候选保留 + 方块候选独立）；若现场要聚焦 §三.4 的 unresolved（双候选都符合
几何）分支，属场景参数级改动（把 offset 收敛回 0 并向红槽再放第二块，能力受
布局块数限制，需与 #1335 确认）。

## 确认词与运行保护（#1341 纪律 5,违反即拒绝）

- 缺 `--confirm-manual-run`：只打印说明,不连接、不注入（退出码 2）；
- 非交互环境（stdin 无 tty / CI 环境变量存在）：直接拒绝（退出码 2）；
- 运行前打印 git commit、layout（含 digest）、scenario、输出目录,并要求输入固定
  确认词 **`确认人工验收运行`**（可用 `--confirmed-word` 覆盖,README 与脚本默认一致）；
- 不创建 PR、不改配置、不自动重抽任务卡、不自动重复场景。

## 证据目录（`data/acceptance/<run-id>/`；源目录 data/logs、data/images 全程只读）

| 项 | 说明 |
| -- | ---- |
| `run.json` | layout_id/scenario/起止时间/git commit/配置说明（config_note） |
| `report.json` | 时间线/注入结果/观察初判/失败阶段/自动判定+人工复核位 |
| `logs/agent.log` | Agent JSONL 日志合并副本（旧→新升序；证据目录唯一落点） |
| `logs/{ts}.log` | Agent 原始日志文件副本（按源保留） |
| `logs/speech|eai_box/` | 对应源日志副本（按 list_log_files 按源过滤，不混淆） |
| `images/` | simulator 采图与证据卡图副本 |
| `evidence/` | Agent 证据层文件副本（report_*/assembly_*/height_catalog_* 等） |
| `snapshots/` | 运行期公开视图+快照采样序列（含机器人位姿渐变） |
| `final_snapshot.json` / `final_view.json` | simulator 最终世界真值 |
| `manifest.json` | 证据采集清单：每个取证项的文件数/复制失败/「不可得原因」 |

采集不到的项（如 simulator 日志只回终端无文件）在 manifest 列「不可得原因」,不静默。

观察收口口径：生产侧任务完成路径**不写 JSONL 收口日志**（只播 wav + GUI
Socket.IO TASK_COMPLETED + save_report），收口正则覆盖失败/不完整/取消/停止
（`task2_incomplete` 是任务二唯一的不完整收口日志）；任务正常完成时观察窗口以
`placed` 步骤日志收口或观察超时结束（超时只记 info 事件，不计业务失败）。

## 退出码（与 pytest 无关）

| 码 | 含义 |
| -- | ---- |
| 0 | 本次注入与证据采集完整完成（不评判任务对错） |
| 1 | 注入失败 / 触发未达成 / 证据缺失（如实反映） |
| 2 | 用法错误（缺确认参数 / 非交互环境 / 确认词不匹配 / 场景或布局错误） |

> **退出码不等价于 pytest 通过**：报告中的判定（anomaly_recognized 等）只是基于
> 日志关键词的初判,真实结论由操作员对照 GUI 流水/语音在 `operator_verdict` 复核。

## 与 pytest/CI 的关系

- 本包不进 pytest/CI：包内无 `test_*.py`,无 pytest 收集路径;不发 PR、不改配置。
- 纯函数自检走 `uv run python -m tools.acceptance.selfcheck`（离线干跑,退出码 0=通过,
  1=失败）。自检覆盖布局加载/场景构建/坐标换算/注入失败如实记录/日志 tail/
  报告落盘/证据清单,不替代 L0~L3 测试与现场验收。

## 依赖

- 运行时仅用仓库既有依赖：`httpx`（dev extra;根 AGENTS.md 全 extras 环境）、
  `PyYAML`（主依赖）、`embodied_agent.gui.logs.reader`（日志归一化,src 公共能力）、
  `simulator.world.coords`（坐标换算唯一实现）。无新增依赖。

## 布局要求

固定读取仓库根 `data/sim_layouts/bj1-1/`(layout.yaml + 任务卡图)。目录缺失/损坏
直接报错退出,不静默回退其它布局;布局是仿真器侧档案(data/ 已 gitignore),
首次使用请先在仿真器保存/恢复 `bj1-1` 布局或从既有 data/ 目录拷贝。

## 契约微调说明（相对 #1341 建议签名）

- `inject_fault(event, *, world)`：`world` 在跨进程实现里是「面板公开 REST 会话」
  （`PanelApi`）,不可能持有 `SimWorld` 进程内实例;语义=已启动 simulator 的公开
  状态通道,只改 simulator 世界状态。
- `wait_for_trigger(trigger, *, timeout_s)`：`StateWaiter` 类方法（需持有日志 tail
  与面板会话两个依赖,模块级函数无法携带;名称与职责保持）。
- `build_debug_report(..., truth: WorldSnapshot)`：`truth` 为最终真值 dict
  （GET /api/snapshot 序列化形态）,跨进程无类型对象。
