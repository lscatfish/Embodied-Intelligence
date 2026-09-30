# task2_verify — 任务二验证套件（实机数据 + Sim 全流程）

- 创建时间：2026-09-25
- 贡献人：主代理（用户裁决：e2e 自 pytest 测试环境迁出，独立成验证文件夹——
  按构造布局/状态跑全流程、如实暴露业务问题，不做修正/兜底，不加探针）

## 这是什么

任务二的**全部验证**入口：真实业务管线（标定服务 + AssemblyTaskRunner 全链）
跑在实机数据 rig 上（随库 fixtures/runtime 点位/站位/相机模型 + bj2 受版本控制
> 2026-09-29 浓缩（45→19，决赛后裁决：同问题只留覆盖面最大者）：删漂移小量级×4、
> 初始旋转中量级×2、S2/S3/S4、cal 九个（浓缩为 skip/推荐全链/自举三锚点）、
> 分裂 chain 侧×3、4+2 同族换色×5；f1 保留（补偿学习扛大扭转独家）。
> 新增 3 场景规格与 rig 重对齐待办见 docs/devlog/2026-09/2026-09-29-task2verify浓缩45到19.md。

布局 fixture + 实机反算相机安装 #1936 + 真机下压口径 #1935），按场景清单逐个
执行并出具误差归因报告。**不是 pytest 测试**：场景失败 = 业务问题暴露，
记录诊断后继续跑，退出码汇总成败——跑的人看报告，不看绿灯。

两类场景：

- **任务链**（原 e2e 场景矩阵，断言口径原样迁移）：S0 基线 / S1a·S1b 托盘
  旋转 / S2 块旋转 / S3·S4 部分可见 / S5 同色消歧 / S6 小角度角落槽复检 /
  F1 总决赛九块单叠放（orchestrator 全链）。
- **鲁棒性 R 系列**（合理强度上压，2026-09-26 用户裁决）：R1 连续三步间托盘
  扰动（局部可见/换向/回正，入槽块随动）/ R2 源区拍不全 + 步间裁判搬块 /
  R3 同色诱饵×局部可见×托盘旋转叠加 / R4 大杂烩（全扰动通道叠加）。**合理
  边界契约先行**：所有槽 wide 位 6/6 可见、每块至少一个源站位四角可见——
  物理不可解的布置（哪都拍不到）不造，契约破即场景红。
- **标定链 CAL**（e×旋转误差归因，§3.4）：贴块误差注入（R2 实测 1.28mm /
  眼控极限 3mm）× 自检开关，每场景全新标定 + 六块 ±45° 任务，逐步落点误差
  对照 2·sin(δ/2)·‖e‖ 预测——定量暴露「跳过自检的快速会话继承贴块误差」。
  其中 `cal_final_matrix` 为最终复合对照矩阵：拍照不全（S3 局部可见 + 步间
  托盘 judge 移动 5° 小角度）× 六块 ±45° 的最复合任务场景下，四方案（直接
  一次标定 ± 45° 自检 × 模型对准 #1942 ± 45° 自检）端到端对照，逐步误差按
  0.8mm 人眼可见阈值计数。

## 用法

```bash
uv run python tools/task2_verify/main.py --list                # 场景清单
uv run python tools/task2_verify/main.py                       # 全部（~20-30min，GPU）
uv run python tools/task2_verify/main.py --only s0_baseline,cal_skip_selfcheck
uv run python tools/task2_verify/main.py --out-dir data/task2_verify/manual1
```

依赖（同原 e2e 门控）：playwright + 系统 Edge + 独显 GPU（真 WebGL 出图）；
runtime/材质档案随库 **按场景分体系**：`fixtures/rigs/<场景名>/` 每场景独立一套
runtime（点位/相机模型/颜色档案）+ sim_profiles（激活材质档案）+ 可选
`env.overlay.json`（黑盒 env 覆盖层），互不影响、单独调某场景改它自己的目录；
`_template/` 为共享基准（进程内 rig 过渡期消费）。`EMBODIED_RUNTIME_CONFIG`
可指向本地实机 runtime_config 做实机口径调试（各场景一并覆盖）。GPU 出图互斥沿用机器级 filelock 口径（见 tests/AGENTS.md）。

产出：控制台逐场景诊断 + 汇总表；`<out>/report.json`；每场景 trace.jsonl/
证据图/outcome_summary 在 `<out>/rig/<rig 名>/<场景名>/`。

## 黑盒驱动（2026-09-30 用户裁决方向，迁移中）

`blackbox_driver.py`：spawn 生产双进程（`embodied-sim` 三件套 + `embodied-agent
serve` 生产组合根），经生产注入式命令端点 `POST /api/task/direct`（清单直给、
零 AI/语音）驱动 task2，断言 `data/evidence/report_task2_*.json`——零影子装配，
业务动验证自动跟随。跑法::

    uv run python tools/task2_verify/blackbox_driver.py --scene s0_baseline

迁移状态：s0_baseline 首批打通；其余场景自进程内 rig（main.py）逐个迁移，
全部迁完后 rig 影子装配退役。

## 文件词典

- `main.py` — CLI 入口（场景选择/rig 装配编排/汇总报告/退出码）。
- `harness.py` — 端到端装配 harness（自 e2e `test_task2_sim_chain.py` 迁出：
  rig 装配/场景重摆/颜色采样/卡片驱动/诚实契约断言；加 finals 模型快照移植）。
- `calibration_flow.py` — 标定全流程驱动（自 `calibration_replay.py` 迁出并
  参数化：`anchor_e_m` 贴偏注入、`selfcheck` 开关；生产服务对象直驱）。
- `scenarios.py` — 场景注册表（任务链 S 系列 + F1 + 标定链 CAL 系列）。
- `analysis.py` — 误差归因（逐步 |块心−槽心|、e×旋转预测、JSON 报告）。
- `linked_rig_testkit.py` / `trace_recorder.py` / `e2e_trace.py` /
  `judge_actions.py` — 自 tests/embodied_agent/e2e 原样迁出的装配/记录/追踪/
  裁判件（仅本包消费；tests/simulator 与 tests/embodied_agent 的 testkit 经
  sys.path 复用，不复制）。
- `fixtures/sim_layouts/` — BJ1 受版本控制布局 fixture（含 LFS 图片）。

## 预热与预算口径（强制，#1014 教训，自原 e2e AGENTS.md 迁入）

- **rig 恒预热**：`start_linked_rig` 内 `await asyncio.to_thread(capture.prepare)`
  （ADR 0025 决策 3，与生产 runner 同口径）。WebGL 冷启动（浏览器拉起 + 出图页
  就绪 + 首帧全量纹理下发）本机实测 ~7s，远超 VmClient 5s 事务超时——不预热
  则首个 CAPTURE 必超时、冷却断路器打开、链路中止。
- **预算分层**：冷启动成本只归 prepare（首帧全量纹理下发受 #989 10s 红线
  约束）；CAPTURE 稳态毫秒级，VmClient 5s 超时只在预热后成立。新 rig/新渲染
  路径必须走同一预热纪律。
- **不进 CI**（用户裁决 2026-08-31）：本套件依赖 playwright + 系统 Edge +
  独显 GPU（点位/档案已随库 fixtures 自包含，但 CI 无 GPU 出图环境），
  本地按需跑是唯一验收口径。

## 铁律

- 只调用业务管线，不修改 src/、不加探针隐藏问题（tools/AGENTS.md 同款）。
- 场景失败不修测试不降断言——那是业务问题，报告里见。
