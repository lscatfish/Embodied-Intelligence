# 复检远候选弃用补完 + 足迹门放宽（2026-09-28）

## 改动
1. `motion/optical_centering.py` 两处同构（`measure_placement_centered` / `measure_on_surface`）：
   `fine_far_reject` 判定挪到 `prior_redirect` 短路之前——粗拍远候选改道期望位后精拍仍只有
   远处同色物时，旧序返回被污染的精拍远候选（谎报 position_out_of_tolerance），弃用分支不可达；
   现按未检出处理（`replace(latest, selected/measured=None, failure="not_detected")`，证据帧保留）。
2. `vision/surface_geometry.py`：`footprint_margin_m` 1mm → 8mm——28mm 块叠 30mm 承载
   完美对中仅 1mm/边富余，1mm 门 = 偏差预算 2mm，而承载复测与叠放复检两次独立测量相对噪声
   实测 3.5mm（2026-09-28 仿真青→紫 3.5mm 误杀）；8mm 门 = 预算 9mm，仍拦真半悬空（≥10mm）
   与落错位（≥75mm）。

## 测试（uv run pytest，2026-09-28）
- `tests/embodied_agent/agent/test_centered_measurement.py tests/embodied_agent/vision/test_surface_service.py tests/embodied_agent/agent/test_assembly_sequence.py` → **82 passed** (2.93s)
- `tests/embodied_agent/agent/` → **559 passed** (15.92s)
- `tests/embodied_agent/vision/` → **421 passed, 28 skipped** (12.11s)

新增用例：`test_measure_placement_coarse_far_fine_far_not_detected`、
`test_measure_on_surface_coarse_far_fine_far_not_detected`（双 decoy 复现 2026-09-28 蓝块
84.6mm 事故形态）、`test_stack_offset_5mm_within_margin_passes`（28mm 块偏 5mm 判过，
锁 8mm 门噪声吸收）。结论：全绿，无回归。
