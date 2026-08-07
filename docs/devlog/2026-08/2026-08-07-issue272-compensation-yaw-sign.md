# 2026-08-07 放置自动补偿 yaw 方向、估计器静差与守卫修复（issue #272）

## 背景

2026-08-07 上机学习会话出现 yaw 逐轮发散：第一块放准，第二块起越学越歪，每轮约 −1°。
同时 r3 残留绿块被误识别为绿托盘（距离真托盘 89 mm），导致橙块误放红槽并连锁触发
「未检出 RED 托盘」；补偿页完成态缺少出口，会话结束后卡死。

## 根因

1. **yaw 施加方向反转**：旧实现把世界系 yaw 补偿当作法兰局部最右乘 Rz(γ) 施加。放置姿态下法兰 z 与世界 z 反平行，局部 +γ = 世界 −γ，学习闭环正反馈，每轮约 −1° 发散。
2. **估计器静差**：旧实现把「残差负值」（应追加的修正增量）当总补偿绝对读数做 EMA，闭环稳态只剩一半偏置（est* = −bias/2），验证验收永远过不了线。
3. **守卫缺失**：同色多候选、托盘位置大幅漂移、框角跳变均无显式拦截，让 89 mm 外残留块污染经验。

## 修改文件

**src**
- `calibration/compensation.py`：`apply_world_compensation` 取代 `derive_compensation`；估计器改为积分式递推 `est += alpha·delta`，无静差。
- `calibration/compensation_store.py`：经验 schema v3，新增 `xy_active` / `yaw_active` 通道字段；v1/v2 旧经验加载自动备份清零。
- `calibration/compensation_session.py`：严格守卫三件套（同色歧义、托盘位置容差、框角一致性）；`dismiss` 完成态出口；结构化 `report` 与 `verdict_history`；层/通道掩码合成；`set_layers` / `reset_experience` 审计埋点。
- `robot/service.py`：合成路径按世界系施加补偿。
- `agent/tasks/assembly_step.py`：生产装配选中托盘偏离建图先验 >25 mm 记 `tray_hint_deviation` warning（不拒放，在线跟随归 P1 #273）。
- `gui/api/placement_compensation.py`：`dismiss` 路由与 `layers` 通道字段透传。
- `gui/frontend`：`PlacementCompensationView.vue` 重做（报告表格、verdict A/B、 dismiss、XY/yaw 开关），`api.js` 与 `locales zh/en` 同步。

**tests**
- `test_compensation.py`：世界系施加与估计器闭环语义。
- `test_compensation_store.py`：schema v3 与 v2 拒绝。
- `test_compensation_session.py`：fake 真实朝向 + 物理一致落点建模 + 守卫/完成态/通道/收敛回归。
- `test_placement_compensation_routes.py`：`dismiss` 与通道透传。
- `test_robot_service.py`：z 朝下符号回归。

## 关键设计（逐题拷问定案）

- **世界系施加与测量同系**：`apply_world_compensation` 平移直接加、yaw 绕世界 z 左乘 Rz(γ)⊗q，垂直性保持（Rz(γ)ẑ=ẑ）。
- **积分式递推无静差**：`est += alpha·delta`，alpha=0.5 同时是遗忘率（旧观测按 (1−alpha)^n 衰减）。用户最初怀疑「对久远数据惩罚不够」——EMA 本就指数遗忘，真因是施加方向反转 + 静差。
- **会话严格守卫三件套**：① 同色多候选 → `tray_ambiguous` 失败；② 托盘位置相对会话首测建档偏差 >15 mm → `tray_position_anomaly` 失败；③ 框角相对该托盘上轮跳变 >1.5° → `skipped_frame_guard`，yaw 拒学、XY 照学。生产侧因托盘可能合法移动，只加 `tray_hint_deviation` warning 不硬拒，在线跟随归 P1 #273。
- **通道级启停作 yaw 安全阀**：`global_active` / `tray_active` 两层之上叠加 `xy_active` / `yaw_active`，合成按通道掩码。
- **dismiss + 续学语义**：完成态经 dismiss 回到 idle，新会话在既有经验上继续递推（续学），清空只能走 `reset_experience` 显式操作，对齐六自由度「继续校正」。

## 测试结果

- `uv run pytest tests/ tools/place_verify/tests/`：1134 通过、2 跳过。
- `ruff check src/ tests/` 干净；`tools/vm_tcp_test` 3 个 ruff 报错经净基线证实为预存。
- 前端 `npm run build` 成功。

## 遗留 / 下一步

- 上机验证：学习 3 轮 yaw 收敛到几度内、验证模式过验收线。
- BLUE 颜色档案过期需现场重标定（复检失败 ×3 根因，非代码问题）。
- 验证门槛（0.4/0.3 mm）与噪声地板关系待上机数据再评估。
