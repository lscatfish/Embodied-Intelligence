# 2026-08-21 标定会话内 jog 通道（issue #668）

## 背景

`RobotOperationGate` 会话级租约：`/calibration/homography/start`（owner="homography"）
从 start 持到 finish/cancel，`/api/debug/arm/*` 写端点逐请求 acquire → 会话期间必 409，
页面顶部 ArmMovePanel 全锁。平面标定有会话内 jog 端点豁免；相机模型标定没有——
anchor 靠服务自动下降没暴露，tip 双触（#658）"请 z 向点动下降接触"直接无路。
短期修补：照平面标定 `/calibration/plane/jog` 既有模式补会话内 jog（长期统一进 #667）。

## 修改文件

- `src/embodied_agent/calibration/homography_sweep.py` — `HomographySweepService` 增
  `async jog(*, axis, direction, translation_step_mm)`：仅 `phase in ("anchor", "tip")`
  放行，sweep/review 相位拒绝并提示「扫点期间禁止点动」（网格点位由基准位姿推算，
  手动移位破坏点对恒等式 world = F + (P_obs − P_i)）；运动走
  `PlacementMotion.jog_translation`（start 时与 `_motion` 一并经 `start_placement()`
  建立 `_jog_motion`，cancel/finish 释放，照 plane_service 同路径）；仅平移
  （axis x/y/z）、步长须在 `JOG_TRANSLATION_STEPS_MM` 内（复用 plane_session 常量，
  不重复实现）；返回当前位姿（GETPOSE）供前端回显。
- `src/embodied_agent/gui/api/homography.py` — 增 `POST /calibration/homography/jog`
  （请求体 `{axis, direction, translation_step_mm}`，照 `plane_jog` 抄）+
  `GET /calibration/homography/jog_steps`（复用 `JOG_TRANSLATION_STEPS_MM`）。
  会话内运动不经 gate（豁免），gate 无需改动。
- 前端 `HomographyView.vue` / `api.js` — 相机模型标定区 anchor/tip 阶段显示 jog 排
  （轴选 X/Y/Z + 步长下拉 + ± 按钮），调新 api `homographyJog`/`homographyJogSteps`；
  locale 复用 `plane.jog*` 键，不新造；`dist` 重建入库。
- 测试 — `test_homography_sweep.py`（service jog 相位/参数/位移断言，FakeMotionManager
  补 `start_placement`）、`test_calibration_api.py`（REST jog 端点 + jog_steps，
  calibration_app 夹具 robot 补 `move_rel`）、`test_route_contract.py`（两条新端点）、
  `test_homography_frontend_contract.py`（前端 jog 排与端点契约）。
- 文档 — `calibration/AGENTS.md`（会话 jog 相位限制）、`gui/AGENTS.md`（标定路由表
  两条端点 + 「会话内 jog 不经 gate」一句 + 前端 api.js 清单）。

## 测试结果

- `tests/embodied_agent/vision/test_homography_sweep.py` + `test_route_contract.py` +
  `test_homography_frontend_contract.py`：28 passed。
- `tests/embodied_agent/vision/test_calibration_api.py`：28 passed。
- 前端 `npm test`：7 files / 26 passed；`npm run build` 成功（dist 已重建）。
- 全量 `uv run pytest tests/ -q`：待交付前跑（见遗留）。

## 遗留问题或下一步计划

- tip 流程「请 z 向点动下降接触标定块顶面后确认」在本通道落地后真实可走通
  （#658 双触不再只能 skip），需现场真机验证。
- 本通道是短期止血，长期随 #667 运动控制器模块 ID 互斥激活统一收敛
  （ArmMovePanel / RobotOperationGate / 其他会话 jog 一并统一）。
- jog 期间未做图像联动刷新（沿用现有拍照确认视野按钮），按方案不做。
