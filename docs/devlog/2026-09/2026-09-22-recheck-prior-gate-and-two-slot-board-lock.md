# 复检期望位先验门 + 两点定板（#1889 修复）

会话：2026-09-22（晚）。关联 issue：#1889（复检假超差）、板对齐两点定板（#1889 评论区手性论证）。

## 新增/变更功能点

1. **复检期望位先验门**（`motion/optical_centering.py`，#1889 核心）
   - `CenteredMeasurement.measure_placement` / `measure_on_surface` 的粗拍 detect：选中候选离期望超
     `_RECHECK_EXPECTED_PLAUSIBILITY_M = 0.05m` 时判候选不可信（同色托盘槽/贴边截断误检，事故实测假候选
     114mm = 两托盘间距），归中目标改按期望位像素（`_expected_pixel`：世界→像素投影，reobserve 反解回世界即期望位）。
   - 先验门改道后精拍为空 = 期望位没有块 → 返回诚实 not_detected（走既有失败/恢复路径），不上抛
     OpticalCenteringError（归中异常语义保留给"对测得目标归中后丢失"）。
   - 仅复检两入口启用：找块不启用（源区块可合法远离档案位）、找槽不启用（板重摆是 board_follow 本职场景，槽先验过期是常态）。
   - 触发时留 `task_optical_centering` 日志行（"已按期望位归中复检"）。
2. **两点定板**（`calibration/board/pose.py` + `agent/workspace.py`）
   - `estimate_board_transform` `min_inliers` 3→2：六槽颜色互异 → 两点连线方向唯一钉死旋转角（手性论证：镜像解
     属反射变换，物理板只能平移+旋转，标记点集手性使镜像不可达）。1 槽仍拒（旋转角自由）。
   - 基线护栏 `_MIN_PAIR_BASELINE_M = 0.10m`：两点（原生或剔离群后剩两点）基线不足一个槽距时角度噪声
     ≈ √2·3mm/基线 > 2°，拒绝估计。放在多数原则之后，同时覆盖"6 槽剔到剩 2 内点"路径。
   - `align_at_game_start` 门槛 `< 3` → `< 2`。
3. **复检失败四值日志**（`vision/service.py`）：`_log_recheck_failure` 唯一实现，legacy `measure_placement` 与
   `measure_block_on_surface` 两处消费；`recheck_failed` 行含 expected/measured/distance/容差门 + failure 类别。

## 测试结果

- 新增 9 例：先验门 4 例（改道归中/改道后空检诚实失败/近候选不改道/表面复检同款）+ 板位姿 4 例（单槽拒绝/
  短基线拒绝/两点对角锁定含全板还原与旋转符号/两点颜色认错拒算）+ 四值日志 1 例。
- `tests/embodied_agent/agent/ + calibration/ + vision/` 全量 1281 passed；ruff check/format 通过。

## 设计取舍记录

- 候选防御收敛为"归中目标防御"而非"verdict 级改判"：改道后精拍在期望位画面中心定论，块在则测得真值；
  块不在则 not_detected 走恢复链（sub_stations 已补，恢复能力在）。不把托盘 constellation 塞进视觉层。
- 50mm 门的依据：PickTarget 放置刚执行（新鲜真值），容差门 10mm 的 5 倍、块自半径 15mm 之上；实测布局托盘槽
  间距 ≥110mm，假候选必然超门。局限：假候选若恰好落在期望 50mm 内（现网布局不存在）不被拦截。

## 遗留问题 / 下一步

- #1889 检测级（贴边轮廓 `edge_truncated` 标记、世界系方形门）未做——流程级已闭环，检测级留待复发再评。
- sub_stations 为空时启动告警（#1889 待讨论项 1）未做。
