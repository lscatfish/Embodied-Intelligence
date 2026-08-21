# 2026-08-21 失效经验入账作废（issue #659）

## 背景

2026-08-21 现场两轮学习会话 yaw 全面失控，逐样本数据重放（26/26 样本拟合 ≤0.29°）定位四条独立根因（#658 锁抓取 rz 消角失效、#659 失效经验重绑复活、#660 面积估高渗色漂移、#661 anchor z 框架压缩量污染）。本刀修 #659。

## 机制与修复

- 现场实锤：重标定（新相机模型指纹）后首笔样本入账，`record_observation` 经
  `for_session_checkpoint` 把失效态（旧板 yaw 偏移 +69.97°、旧学习 +2.36°）原样重绑到
  新指纹并持久化——读路径的指纹闸（`correction_snapshot` 未绑定返回零）只拦读不拦写，
  旧值从第二笔样本起复活施加（幻影修正 −17.67°，6 个整齐摆放的块全部放成 −17.6°）。
- 修复：`record_observation` 的 prepare 在发现状态未绑定当前指纹时，先按
  `reset_for_current_calibration` 语义清零估计/锚点/板偏移再入账绑定——失效=作废，
  不沉睡、不复活。通道启停标记保留（issue #281 语义不变）。

## 修改文件

- `src/embodied_agent/calibration/compensation_experience.py`（prepare 前置作废守卫）
- `tests/embodied_agent/agent/test_compensation_experience.py`（TestUnboundPurge 三例：
  失效态首笔入账清零再绑、启停标记保留、已绑定态正常入账不受影响）
- `docs/calibration/correction-chain.md`（失效链表下补失效语义说明）

## 测试结果

- 新增 3 用例先红后绿（复现板偏移 +69.97° 复活 → 修复后清零）；
- `tests/embodied_agent/agent/test_compensation_experience.py` 15/15 通过；
- 全量 `uv run pytest tests/ -q` 通过；ruff check/format 通过。

## 遗留

- #658（抓取 rz 回规范角 + 双触杯尖）、#660/#661（高度触摸化）、#662（yaw 门首样本豁免）
  按 3→4→1→2 顺序后续施工。
