# 2026-08-21 抓取规范角就近对正恢复 + 杯尖偏心双触测量（issue #658，ADR 0023）

## 背景

2026-08-21 现场两轮学习会话 yaw 全面失控，数据重放（26/26 样本，最大偏差 0.29°）实锤
#648 锁抓取 rz 拿掉了消角环节：落地角 ≡ θ_b + (place_rz − pick_rz)，块源区随机朝向 1:1
传入槽位，yaw 学习前提（残差天然只有几度）失效。用户裁定恢复规范角就近对正（消角），
杯尖偏心用简化双触测量复活（不恢复旧三姿态压点 t̄ 链）。ADR 0022 标记推翻，ADR 0023 落档。

## 修改文件

### 生产代码

- `robot/placement_math.py`：恢复 `nearest_square_alignment_rad`（#268）；新增
  `grip_eccentricity_offset_xy`（[Rz(rz_ref)−Rz(rz_pick)]·w 相对式回退）；PickTarget 注释更新。
- `robot/service.py`：`compute_pick_target` 恢复就近对正（`current_rz_rad` 关键字参数），
  ΔR 右乘后按 rz 差回退杯尖偏心；`pick_at` 恢复行首 `get_pose()`（就近对正参照）。
- `robot/placement_composition.py`：校正栈新增 `grip_eccentricity_xy`（几何层，
  `without_compensation` 保留）。
- `calibration/cup_eccentricity.py`（新建）：双触解算纯数学——
  `(Rz(rz_a)−Rz(rz_b))·w = F_b−F_a` 2×2 精确解；守卫（yaw 间隔 90°±15° / 倾斜一致 ≤2° /
  z 一致 ≤2mm / |w|≤20mm）拒收抛 `CupEccentricityError`。
- `calibration/camera_model_store.py`：`cup_eccentricity_xy` 随模型一同持久化、进内容
  指纹（重测即失效链触发）；v1 旧文件无此键按旧公式校验（首次重发布即写新格式，
  全现场文件换季后分支可删）；`update_plane_archives` 携带不丢。
- `calibration/homography_sweep.py`：anchor 确认后进入可选 `tip` 相位——
  `tip_prepare(side)`（臂移到 anchor 点上方 50mm、观察位 rz±45° 的 ΔR 校正姿态，
  注入 `verticality_correction_provider` 保证与生产抓取同姿态族）、
  `tip_confirm(side)`（z 窗口校验 + 记录，双触齐即解算，守卫拒收清空重触）、
  `tip_skip`（完成/跳过进扫点，未测量置零并记警告日志）；finish 随模型发布 w。
- `cli.py`：杯尖偏心内存快照 holder（相机模型订阅热更新，校正栈提供者同步调用不读盘）。
- `gui/api/homography.py` + `gui/api/router.py`：三个 REST 端点 + verticality 注入接线。

### 前端

- `HomographyView.vue`：tip 相位卡片（就位/确认 ×2 + 结果展示 + 跳过/进入扫点）；
  `api.js` 三方法；`locales/zh|en.json` `homography.tip*` 键；dist 重建。

### 测试

- 恢复并适配 `TestPickNearestAlignment` 5 例（git 历史 43cb4d7）+ 新增
  `TestGripEccentricityRetreat` 4 例（零偏心/参照 rz 恒零/90° 回退常量值/端到端）；
- 新建 `test_cup_eccentricity.py` 7 例（精确恢复 ×3 + 四类守卫拒收）；
- store 测试 3 例（偏心往返+指纹变化 / update_plane_archives 携带 / v1 旧文件兼容加载）；
- sweep 会话/REST/路由契约测试适配 tip 相位（相位守卫、解算发布、跳过置零、z 窗口）。

### 文档

- ADR 0023 新建；ADR 0022 标记已推翻；`docs/任务二全流程与误差修正体系.md` §0/§3.3/§4
  恢复就近对正语义（含证伪教训）；`correction-chain.md` ③层改写；九点指南流程加 tip 步；
  robot/calibration/gui AGENTS.md 同步。

## 测试结果

- 全量 `uv run pytest tests/ -q`：1819 passed / 5 skipped；ruff check/format 通过；
  前端 dist 重建完成。

## 遗留

- 未测量（跳过双触）= 回退置零：吸盘明显偏心时旋转抓偏复现（≤0.77·|w|），UI 已明示；
  用户评估硬件调直吸盘杆后 w 应测出 ≈0。
- #660/#661（高度触摸化）为下一刀。
