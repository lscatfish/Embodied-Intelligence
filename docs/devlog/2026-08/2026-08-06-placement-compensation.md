# 2026-08-06 放置自动补偿校正（issue #265）

## 背景

六自由度放置校正消除示教系统误差主项后，实测仍存在 2.4~2.75mm 恒定残余偏置
（`data/place_verify/20260805_123303`，见根因文档第 7.2 节）。本票落地自动补偿闭环：
校正后自动测量残余、递推学习、验证模式考试，生产装配只读消费经验。

## 修改文件

**新增（src）**
- `calibration/compensation.py`：数学层——wrap90 yaw 折叠（含浮点边界保护）、
  `yaw_error_deg`（复检角−抓取角）、`derive_compensation`（世界系偏差→法兰系修正，
  yaw 最右乘保吸盘轴向 Rz(γ)ẑ=ẑ）、`compose_place_corrections`、
  `CompensationDeviation` / `CompensationEstimator`（按托盘 EMA 存总偏置，
  全局层=各托盘均值，托盘层=残差派生，异常拒收）。
- `calibration/compensation_store.py`：经验/会话样本/恢复标记原子持久化
  （runtime_config/calibration/placement_compensation/，写后校验）。
- `calibration/compensation_session.py`：`PlacementCompensationService` 六块双模式会话
  （learn/verify）、随机错排映射（块/框必异色）、每块复检递推更新、轮间人工摆回、
  marker 恢复态、安全取消、验收报告（逐块 <0.4mm 且均值 <0.3mm）。
- `gui/api/placement_compensation.py`：REST adapter。
- `gui/frontend/src/views/PlacementCompensationView.vue`：`/placement-compensation` 页面。

**修改（src）**
- `robot/service.py`：新增 `compute_place_target_for_tray`（三层串联，世界系偏差在
  合成点经 derive 映射到法兰系）与 `set_compensation_provider`；`place_at` 增可选
  `tray_key`；既有 `compute_place_target` 语义不变。
- `motion/flows/base.py`、`motion/flows/task2.py`：`place_block` 增可选 `tray_key` 透传。
- `agent/tasks/assembly_step.py`：生产放置传 `tray_key="T_<托盘色>"`（只读消费补偿层）。
- `gui/api/router.py`、`cli.py`：注册补偿路由、构造服务、provider 注入、操作门复合互斥。
- 前端 api.js / 路由 / 导航 / i18n（顺带清理 zh/en locale 里重复的 `deployWait` 键，
  Python json 解析去重保留较新文案）。

**修改（tools，可 import src）**
- `place_verify/main.py`、`verify_session.py`：provider 升级同一三层次口径
  （指纹绑定 + 层启停），放槽传 tray_key，指令位姿按 for_tray 口径记录。

**测试**
- 新增 `tests/agent/test_compensation.py`（17）、`test_compensation_store.py`（8）、
  `test_compensation_session.py`（11）、`tests/gui/test_placement_compensation_routes.py`（6）。
- 更新既有 fake 的 `place_at`/`place_block` 签名；`test_robot_service.py`/
  `test_core_modules.py` 补 RELEASE_SETTLE_S/GRIP_SETTLE_S 环境隔离
  （现场调参值泄漏曾致默认值断言失败）。

## 关键设计（与用户逐题拷问定案）

- 三层串联 `T_raw ∘ ΔT_mean ∘ ΔC_A ∘ ΔC_B(托盘)`，各层绑三层 Homography 指纹、可独立启停。
- 放置原始 yaw 永远取拍照位姿 rz（垂直性校准只在固定 yaw 成立）；ΔC_yaw 最右乘纯 z
  旋转不破坏吸盘垂直；yaw 参考抓取角，托盘旋转不做主动跟踪（块-框相对角仅诊断）。
- 经验存"应施加的修正量"= 实测残差负值；Z/roll/pitch 视觉不可观测恒等。
- 生产零测量零学习零节拍变化；补偿会话与生产/六自由度校正经 RobotOperationGate 互斥。

## 测试结果

`uv run pytest tests/ tools/place_verify/tests/`：1085 通过、8 跳过、1 失败。
唯一失败 `tests/vision/test_review_fixes.py::test_confirm_stores_real_pixel_coords`
经净基线（stash 后复跑）证实为预存失败，与本票无关。
`ruff check` / `ruff format` 干净；前端 `npm run build` 成功。

## 遗留 / 下一步

- 上机验证：学习 3 轮 → 验证模式逐块 <0.4mm/均值 <0.3mm 验收。
- 操作规程：托盘被动过 → 跑一轮学习即可自愈（平移靠现测天然免疫）。
- 样本带全量特征落盘，为将来离线 ML（漂移/抓取点相关性）留数据；本票不引入 ML 框架。

## 追加：预存失败用例修复（b29c6fd）

- 现象：`tests/vision/test_review_fixes.py::test_confirm_stores_real_pixel_coords`
  失败（sweep 点记 skipped）。经净基线（stash）复跑证实与本票无关，为预存失败。
- 根因：测试未隔离颜色档案目录，读到机器 `runtime_config/calibration/colors/`
  真机采集的 source_area_obs RED 档案（面积窗 ~85000px、S∈[54,146]）；
  合成图色块（60×60=3600px、S=255）被 PROFILE_THEN_DEFAULT 档案优先策略拒检。
  昨日全绿是因为当时档案尚未采集/环境不同——测试隔离漏洞一直潜伏。
- 修复：给 create_router 注入空档案目录的 DetectionService，恢复"无档案走默认阈值"原意。
- 结果：全量 1086 通过、8 跳过、0 失败（首次真正全绿）。生产行为不受影响。

## 追加：状态条"机器人"假绿修复（探活重连风暴）

- 现象：机械臂 TCP 能连上但对端连上即断（臂上 Lua 停摆），日志全是
  "通信失败: 对端断开连接"，状态条却常绿。
- 根因：`TcpLineClient.probe()` 在命令锁被占用时走捷径（writer 在 = 在线）。
  调试页 250ms 轮询持续"重连成功→发命令→对端断开"循环，锁几乎恒被占用且
  writer 常在（刚重连上）→ 探活恒判在线。绿灯判据成了"刚重连上"而非"命令通"。
- 修复：连续通信失败计数（成功清零）；达阈值（2 次）后探活无视锁状态判离线；
  任一事务成功恢复原捷径语义（长运动命令保护不受影响）。
- 测试：新增 2 条回归（重连风暴判离线、成功清零恢复捷径）；全量 1088 通过。
