# 2026-08-21 锁抓取 rz + 尖点标定（t̄）整体下线（issue #648 / ADR 0022）

## 背景与裁决

斜杯杯尖随法兰 rz 画圆锥（2°×158mm≈5mm），#291 的对策是显式测量 t̄ 并逐次现算回退。
2026-08-21 仿真实锤其故障模式：8-08 真机残留 t̄（XY 偏心 3.8mm）配零倾角仿真杯，每次抓取
被杯尖回退人为打偏 3.8mm，仿真吸附判定恒失败；且 t̄ 删除/缓存路径隐蔽（#653 登记的
内存快照与磁盘脱节），污染难以察觉。

用户拍板：抓取 rz 锁定到观察位 rz，杯尖偏心常量化后被 anchor/放置学习天然吸收，
尖点标定整体下线。数学闭环：anchor 触摸与抓取同 rz（anchor 基准含常量偏心）；放置侧
块心-杯尖偏移在放置朝向系里是常量，恰是工具推压向量的参数化。代价：最坏 180° 行进旋转
（杯偏心随 rz 转，正方形 90° 就近对正对称性对偏心不再可用）。

## 修改文件（少兼容纪律：不留 shim，测试同生共死）

**抓取链（锁 rz）**
- `src/embodied_agent/robot/service.py` — `compute_pick_target` rz 锁 `capture_pose.rz`，
  删除 `current_rz_rad` 参数、就近对正与 t̄ 回退；`pick_at` 不再为对正读当前位姿
- `src/embodied_agent/robot/placement_math.py` — `nearest_square_alignment_rad` 退役删除
  （抓取路径唯一使用点随锁 rz 消失）
- `src/embodied_agent/robot/placement_composition.py` — `PlacementCorrectionStack.tool_tip`
  字段删除；`without_compensation` 不再保留工具几何
- `src/embodied_agent/cli.py` — 组装根不再注入 `current_tool_tip()`

**尖点标定全链路删除**
- `src/embodied_agent/calibration/tool_tip.py` — 整文件删除（`solve_tool_tip`/`tip_offset_world`）
- `src/embodied_agent/calibration/verticality_session.py` — TIP_CALIBRATION 阶段与全部
  tip_* 方法（start_tip_calibration/tip_jog/tip_press/tip_press_undo/tip_confirm）、
  `_cached_tool_tip`、`current_tool_tip()`、status_view 的 tool_tip 字段、
  `delete_stored_tool_tip` 删除；`VerticalitySession.tip_presses` 字段删除
- `src/embodied_agent/calibration/verticality.py` — VerticalityStore tool_tip 方法族
  （save/load/status/delete）与 `tool_tip_path` 删除；`fingerprint()` 仅覆盖 ΔR
  （t̄ 退出指纹内容 → 存量指纹失配，旧样本/经验经既有指纹机制自动失效）
- `src/embodied_agent/calibration/homography_sweep.py` — anchor 杯尖化补偿删除
  （anchor 写法兰 XY；`tool_tip_reader` 注入参数删除）
- `src/embodied_agent/calibration/plane_session.py` — 平移点动步长表本地化
  （不再 import 尖点模块常量）
- `src/embodied_agent/gui/api/verticality.py` — `/verticality/session/tip/*` 五个端点与
  `DELETE /verticality/tool-tip` 删除
- `src/embodied_agent/gui/api/homography.py` / `router.py` — `tool_tip_reader` 注入删除
- 前端：`VerticalityView.vue` 尖点区（tip_calibration 阶段面板、complete 阶段入口、
  idle 态 t̄ 状态/删除按钮）删除；`api.js` 尖点客户端方法删除；zh/en 文案 17 键删除；
  dist 重建同提交

**测试面**
- 删除：`tests/embodied_agent/agent/test_tool_tip.py`（13 用例）；
  `test_verticality.py` 的 TestToolTipStore/TestTipCalibration/TestTipPressUndo 与
  TestDeleteStoredData 的 tool_tip 用例；`test_robot_service.py` 的
  TestToolTipPickCompensation；`test_placement_composition.py` 的 t̄ 保留断言；
  `test_verticality_routes.py` 的尖点接缝用例；`testkit_verticality.py` 的尖点几何件
- 改写：`test_robot_service.py` 的就近对正类 → TestPickLockedRz（锁 rz 语义：
  rz 随 capture_pose 不随方块角/当前法兰；pick_at 不再读位姿）；`test_command_sequence`
  调用序列断言去掉 get_pose 首位

**文档**
- 新增 ADR 0022；任务二文档 §0/§3.1/§3.2/§3.3/§4/§11；correction-chain.md（图/表/失效链/
  会话入口）；nine-point-calibration-guide.md（anchor 段落）；根 AGENTS + robot/calibration/
  gui 三个模块 AGENTS

## 测试结果

- 全量后端 1789 passed / 5 skipped（45s）
- 前端 `npm test` 26/26；`npm run build` 通过
- ruff check/format 全绿

## 遗留问题 / 下一步

- 放置学习经验必须从干净状态重学（旧经验含 t̄ 时代残差；指纹失配已保证自动作废，
  用户重标定后重新学习即可）
- 最坏 180° 行进旋转的时间代价真机长节拍下如需优化，可考虑"观察位 rz 可选"，后排
- #653（内存缓存与磁盘脱节全仓扫描）排的同类实例之一（`_cached_tool_tip`）随本票消失，
  其余实例待扫描
- 用户验收路径：重标定（27 点 + 平面模块，阶段 B 块放源区裸台面）→ 放置学习重学 →
  任务二仿真/真机验收（仿真：杯零倾角下抓取 XY 零人为偏移，吸附判定通过）
