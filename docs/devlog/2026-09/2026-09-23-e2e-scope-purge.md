# 2026-09-23 E2E 业务范围外注入清除与真实 bug 定位回归

## 背景

E2E 审查发现 `tests/embodied_agent/e2e/` 存在一批「业务范围以外」的注入——测试用生产部署中不存在的机制让流程通过，掩盖真实缺陷。本轮把严重项全部清除并回归定位。审查清单（按严重度）：

1. `test_task2_parsed_flow.py` 主位重示教：两主位被覆盖为世界真值推导的全可见宽位（z=0.45、光心对盘心/簇心），runtime 配置中不存在——直接抹掉真实示教位 FOV 覆盖缺口；
2. 同文件虚构双区子观察点（`add_sub_station` 自动命名 + 原主位姿）——真实 `observation_stations.json` 只有 target_sub_1 且位姿不同，source 区无子站位；
3. 同文件颜色档案 nadir 双机位采样：虚构 `profile_nadir_probe` 机位 + 世界真值投影定采样框——掩盖复检归中机位洗白缺口（#1860）；
4. `test_task2_sim_chain.py` 同模式 nadir 采样（块顶 + 托盘槽位两组）；
5. `test_task2_sim_chain.py` 直接发布合成真值相机模型（完美网格零残差），跳过生产标定；
6. `linked_rig_testkit.py` rig 启动即发布合成基线模型（系统性，linked/finals/smoke 全组消费）；
7. 四个 task2 e2e 全部用 `FakeCompensation` 空转替身替换生产补偿服务。

## 变更（worktree fix/e2e-scope-purge，本仓 .agents/worktree/e2e-scope-purge）

### test_task2_parsed_flow.py（-225/+38 行）

- 删 `_wide_pose`/`_WIDE_Z_M`（`_source_cluster_center` 保留——裁判搬块落点仍消费）；
- 两主位保持 runtime 真机示教原值，不再覆盖；
- 观测站位改接真实 `runtime_config/observation_stations.json` 副本（target 区挂真实 target_sub_1，source 区无子站位）；
- 颜色档案只从真实目标区主位帧采样，主位检不出的槽即无档案（操作员框选口径），采样断言改为如实空缺；
- 删 nadir 双机位采样整段；`test_calibration_replayed_and_published` 的重示教/宽位投影断言同生共死删除，改写为「站位 = runtime 真实配置」断言。

### test_task2_sim_chain.py（净删 ~70 行）

- 合成真值模型直发删除，换真实标定回放（`replay_bj1_calibration`，#1853 链；回放 tmp 目录须与 base_dir 分开——生产扫点链会在 tmp_path 建 motion_assignments.json，同目录撞 FileExistsError）；
- `_sample_colors` 删第 3/4 组（块顶/槽位 nadir 机位），只保留两真实主位采样。

## 测试结果

- parsed_flow：**5/5 通过**（98.7s）——真实单站位 + 无 nadir 样本下 6+0/6+1/5+1 全闭环，seq=6 紫复检未复现 #1860 miss（与 #1895 泛白第四档/受控回退已合入一致）；
- sim_chain：**8/8 通过**（119.2s，含 ~30s 真实标定回放）——S0-S6 全部场景在真实标定噪声下过 5mm/2° 精度断言；S3/S4/S6 角落槽复检/深查无 nadir 档案仍能检出；
- e2e 全目录回归：**40/40 通过**（376s，含 task1/task2_linked、finals、assembly_smoke、bj1 rig、锁色标准全组）——清除注入后无任何既有测试变红。

## 结论（bug 定位）

原审计预判的「删除注入即复现 #1854/#1860 失败」**没有发生**。原因有二：

1. rig 的 `reanchor_layout_to_waypoints` 会把布局平移到当前 obs 相机落点正下——主位换成真机示教原值后布局跟着走，FOV 覆盖缺口在重锚世界里天然消失。真正的 #1854 档案几何缺口只在 `test_bj1_layout_rig.py`（档案原样、不重锚）里才能复现；
2. #1860 的复检洗白已被 #1895（泛白第四档 + 位置先验受控回退）在生产检测链内消化，单主位档案足够。

即：被清除的三类注入是**过时补丁**——它们防护的问题已被生产修复（#1895）或 rig 重锚机制消解，注入本身反而让测试偏离真实配置。

## 遗留

- #6 linked_rig_testkit 启动合成基线模型（task1/task2_linked/finals/assembly_smoke 消费）与 #7 FakeCompensation 未动：前者是 L2 行为测试的根基设计（删除需整组改真实标定，且其断言本就锁定默认世界+理想机位的行为语义）；后者换真实 PlacementCompensationService 会引入 motion_hub/verticality_store 等 GUI 侧依赖，且会消费真机 experience.json 已知坏数据（T_PURPLE=T_BLUE）。建议另票评估。
- #1854 已关闭（根因 = 现场未绑定补站位的操作问题，现 target_sub_1 已补录）。
- #1860 待用户裁决关闭（失败机理已被 #1895 覆盖；「跨机位多采样入标定页提示」未落地）。
