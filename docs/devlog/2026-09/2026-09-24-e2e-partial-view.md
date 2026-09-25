# 2026-09-24 任务二拍不全场景 e2e（#1917）+ 暴露 final 既有回归（#1918）

## 新增/变更

- 新测试文件 `tests/embodied_agent/e2e/test_task2_partial_view.py`（#1917）：
  - fixture 在 sim_chain 同族 rig（bj1 fixture + runtime 重锚 + 实机 FOV 47.9° + #1853 标定回放模型）上，经**生产示教链**补两个挂载点位：`ObservationStationStore.add_sub_station`（GUI 端点同调用，自动命名）+ `WaypointManager.create/set`（区主位 + 基系 xy 平移、同姿态族）——`source_sub_1`（+0.12x）、`target_sub_2`（−0.09y），零 src 改动（ADR 0014）。
  - P1 块区拍不全：绿/蓝散摆出 source 主位帧（+0.15x，rz 35°/−40°）；几何锁 = 主位恰见 4 块、sub_1 覆盖绿/蓝；严格断言整卡全成。
  - P2 板区拍不全：建图后 judge 托盘 (0,−0.110)（背向既有 sub_1）；几何锁 = 主位 {红,橙,黄} / sub_1 零槽 / sub_2 全 6 槽（新挂载点承重）；严格断言整卡全成。
    **2026-09-24 晚更新**：实机 13:48 重示教 runtime 后本常量失效，已重标定为 (0,−0.170) 且 sub_1 语义改「同位备位（主位子集）」——见 [`2026-09-24-recheck-trust-reform.md`](2026-09-24-recheck-trust-reform.md)。
  - P3 步间大扰动：seq2 前托盘 +45°+平移、seq3 前紫块搬帧外 +rz45°、seq5 前托盘转回 20°；诚实行为断言（judge 按实际触发裁决 + 完成步三自由度 + 诚实中止集合 + 无静默误放）。
  - 可见性全部经生产 VirtualCamera 投影锁死（块顶/槽色块四角 ≥5px 余量），偏差即红。

## 测试结果

- **P3 通过**；P1/P2 止步于 seq2 复检——**暴露 final 既有 P0 回归 #1918**（非本票引入，目的即暴露问题）：
  - 证据链：seq2 绿块表面复检粗拍块位正确 → 精拍测得坐标 ≈ 绿槽色块（块候选缺失，求解锁错同色印刷色块，偏差 78mm）→ PLACEMENT_FAILED → 深查帧 B 块顶贴帧缘 → 携带状态无法确认。精拍帧采样：绿块贴纸 HSV (56,154,161) vs 绿槽色块 (59,236,147)，S 漂移 82 点（#1860 洗白同族）。
  - 对照：`test_task2_sim_chain.py::test_scene0_baseline_mount_points` 在本机 final @ d0dca48b 同一位置同一签名失败——sim_chain S0 在 #1911 合并（a3011799，40/40 全绿）后、#1914（贴纸 v2 + 主光/腕灯变更）合入前未经联动 e2e 验证，缺口由此进入。
- 中止墙之前已验证的业务能力（本票场景真实消费）：
  - P1：source_sub_1 多机位搜索恢复全链（find_missing_block → 帧外绿块检出 → 抓取 → 放置红槽正中、rz 对正）；
  - P2：judge 托盘 −110mm 后 `板位姿跟随(触发 position_deviation): 平移 (−0.1,−110.1)mm, inlier 4, RMS 0.04mm`，seq1 红→黄完成；
  - P3：judge① 托盘 +45° 生效，seq2 诚实中止（携带状态无法确认）断言通过。

## 遗留

- P1/P2 严格完成契约保持红，待 #1918 修复后恢复全绿并补跑 e2e 目录全量回归（40+3），随后 PR 合入。
- #1918 修复方向（A/B 贴纸 v2 vs 光照变更、复检归中精拍机位补锁色覆盖）由其票跟踪。
