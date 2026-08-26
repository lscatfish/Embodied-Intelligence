# 2026-08-21 yaw 学习门首样本豁免（issue #662）

## 背景

用户现场质疑：「万一确实就是错了那么多，按理来说你又应该学进去」——`YAW_LEARN_LIMIT_DEG=10`
硬门对估计器空态首样本同样拦截：重标定/清经验后若真实残差持续超 10°（工具变化、误差台阶），
基准永远建立不起来，后续同残差继续被拒，系统死锁。2026-08-21 现场两轮 26 笔仅 3 笔入账
即死锁放大版（主因 #658，但门的死锁路径独立成立）。

## 修复

- `compensation_session.py`：估计器空态（`sample_count == 0`，新经验/失效作废重建后）首样本
  豁免 10° 门，残差全量入账建基准；后续样本继续受门，伪影防护语义（#268/#547）不变；
  豁免且超限的入账记 `compensation_yaw_baseline_exempt` 审计日志。
- 既有 `test_yaw_outlier_skips_yaw_channel_but_learns_xy` 语义过时（其场景现在首样本即学），
  拆为两例：首样本豁免学习真偏置（−12.5° 收敛）/ 基准建立后轮间 12° 台阶仍全拒学（XY 照学）。

## 修改文件

- `src/embodied_agent/calibration/compensation_session.py`
- `tests/embodied_agent/agent/test_compensation_session.py`
- `src/embodied_agent/calibration/AGENTS.md`（补偿会话条目补豁免语义）

## 测试结果

- 新增 2 用例先红后绿；`tests/embodied_agent/agent/` 642 passed；全量通过；ruff 通过。

## 遗留

- yaw 通道接 ADR 0020 范式迁移（软门 + 待定链 + 连续同向自动迁移）为完整修，留后续跟进
  （#662 候选方向 2）。
