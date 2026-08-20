# 2026-08-21 标定质量闸阈值随分辨率换算（issue #644）

## 修改文件

- `src/embodied_agent/calibration/homography_sweep.py`：finish 两道质量闸（重投影/跨档一致性）阈值从绝对 1.0px 改为 `QUALITY_GATE_PX × image_size[0] / GATE_REFERENCE_WIDTH_PX`（1280 基准，3072 下 2.4px）；报错文案打印实际阈值
- `tests/embodied_agent/vision/test_homography_sweep.py`：`_image_file`/`_make_service` 支持自定义图像尺寸；新增 `_ScaledDetection`（投影 oracle 像素等比缩放 + 逐点交替抖动）；新增 `test_quality_gate_scales_with_image_width` 对偶用例

## 背景与证据

#641 相机 1280×960→3072×2048 后，用户 27 点扫点全 confirmed、finish 被拦。离线复现（log 20260821_034246 原始 27 点，生产同构重建）：新口径重投影 0.69px（未超）但**跨档一致性 1.96px > 1.0 被拦**；同一数据折回旧口径 0.30px / 0.72px 两闸全过——数据物理质量与成功标定（0.365/0.381px）同量级，误拦纯因像素单位随分辨率 ×2.4 而阈值未换算。

## 测试结果

- 新对偶用例：同一 ±1.5px 交替抖动数据，等比 2× 宽度 2560（闸 2.0px）finish 通过且误差 ∈ (1.0, 2.0]；基准 1280（闸 1.0px）被拦。注：3072(3:2) 对 1280(4:3) 是非等比缩放，会破坏方形象素假设，故用 4:3 等比 2560×1920 验证换算机制（闸门公式只读图宽）
- 全量：1768 passed, 19 skipped（test_motion_executor 墙钟计时用例在满载并行下偶发失败，单独重跑通过，与本改动无关）
- ruff check / format 通过

## 遗留

- #644 附带观察：tier_consistency 对量化噪声敏感（抖动实验中位数 2.87px、上限 7.0px），自检口径值得复核（另票）
- #639（单目反解偏高 ~8.5mm）仍未修，本票只解质量闸误拦
