# 2026-09-19 斜角自检（issue #1863 实施部分）

## 背景与目标

锚定触摸靠人工对心，眼控极限 3~5mm 对心偏差作为常向量 e 烘进相机模型世界系：
视觉测量全带 +e、抓取偏心持有 −e，放置回观察位姿态时偏心块绕工具轴摆动，
落点残差 r = (I−Rz(β−α))·e（2026-09-18 实测 α=44.3° → 2.4mm、α=−1.8° →
0.07mm，六步与模型拟合 <0.1mm，证据包见 PR #1865）。本 PR 落地 issue #1863
的方法一：标定后强制「斜角自检闸」+ 相机模型世界偏移通道 + 免对心锚定文案。

## 新增/变更功能点

1. **纯数学模块** `src/embodied_agent/calibration/homography/selfcheck.py`：
   `solve_world_offset(alpha_deg, beta_deg, residual_xy_mm)`（e = (I−Rz(β−α))⁻¹·r
   2×2 精确解，det=4sin²(δ/2)，δ wrap 到 (−90°,90°]，杠杆 <0.1 抛 ValueError）、
   `swing_lever`（2|sin(δ/2)|）。
2. **模型世界偏移通道** `src/embodied_agent/camera/model.py`：
   `GlobalCameraModel.world_offset_mm`（缺省 (0,0)）——像素→世界出口
   （`_intersect_with_matrix`，transform/transform_points/optical_footprint_xy/
   估高共用）统一减去它，`world_to_pixel` 加回保持互逆；序列化非零才落键
   （「键出现语义即格式」，旧 JSON 零偏移字节级兼容、缺键读 (0,0)），
   进 to_dict → 内容指纹（改偏移 = 新指纹 = 旧经验按失效链自动作废）。
3. **SelfCheckStep 序列步骤**（`homography/sweep.py`）：`HOMOGRAPHY_SEQUENCE`
   变 (locate, sweep, selfcheck, review)，skippable=False。候选模型求解自
   ReviewFinishStep._finish 提炼为可复用入口（`HomographyStep._solve_candidate`
   + `CandidateSolve`，全部质量闸随之前移），会话缓存 `session.candidate`
   （review 复用不重解；重扫/剔除失效，finish 重解并转移自检测得的世界偏移
   ——e 修正锚定世界原点，与扫点点对质量正交）。舞步：观察拍 → 就近对正角
   α → 杠杆不足 0.35 预旋 ±40° 一次（仍不足 0.3 报错）→ 抓起（α，z=锚定
   块顶接触高度 −4mm）→ 原位放回（β）→ 复检残差 → 反解 e；|e|>0.5mm 自动
   回写候选模型并复检一次；修正后 |r|≤0.5mm 通过，仍超则 done=True 进
   review 展示但 finish 拒绝发布（「锚定/模型存在系统偏移」）。会话状态
   `session.selfcheck` 存档（state/alpha_deg/lever/residual_mm/solved_e_mm/
   corrected/passed/world_offset_mm/pre_rotated）序列化带出。
4. **阈值参数**（sweep.py 常量）：预旋触发 0.35（≈20°）、预旋后下限 0.30、
   预旋角 40°、压深 4mm、e 校正阈 0.5mm、通过残差阈 0.5mm、数学拒解杠杆 0.1。
5. **GUI**：后端通用步骤端点零改动透传；`GET /status` 补 `world_offset_mm`。
   前端 `HomographyView.vue` 斜角自检卡片（一键「开始斜角自检」、进行中状态、
   结果框：α/杠杆/残差 r/解出偏移 e/已自动校正徽标/通过与否，未通过给中文
   指引），会话恢复读 `session.selfcheck`；模型卡显示世界偏移校正；anchor
   门禁文案（anchor.py + 前端 zh/en 词典）「顶面中心」→「顶面任意位置
   （无需对心）」。
6. **文档**：任务二文档 §3.4 新小节、§3.1/§11 同步；calibration/camera/gui/
   tests 各 AGENTS.md 文件清单与契约同步。

## 测试结果

- 新增：`tests/embodied_agent/calibration/test_homography_selfcheck.py`（L0：
  2026-09-18 真实六步回归——五步 |α|≥12° 反解 e 全落 (−3.2..−2.9, +0.4..+0.9)，
  均值 e 前向预测全部六步 ≤0.2mm，α=−1.84° 步杠杆不足拒解；wrap/杠杆口径）、
  `test_homography_selfcheck_session.py`（L1：e=(−3.06,+0.69)mm 场景解出
  e≈真值/自动校正/复检 r≈0/发布落 world_offset；e=0 直接过；交替滑移 ±1.5mm
  阻断发布不落库；预旋后杠杆不足报错；重扫转移偏移；必需步拒跳）、
  camera 侧 offset 往返互逆/指纹变化/旧 JSON 兼容、gui 前后端契约用例、
  前端 vitest 3 例。
- testkit：`CarriedBlockRobot`（携带块物理世界替身：grip 记工具系偏移、
  release 块随法兰刚体旋转——物理事实输入，非生产数学复刻）；FakeRobot 加
  grip/release 计数桩；`_run_to_review` 驱动过自检；settle 归零。
- 回归：`uv run pytest tests/embodied_agent/ -q -m "not webgl_gpu and not optix_gpu"`
  2039 passed / 12 skipped；`tests/robot_protocol/ tests/simulator/` 快速通道
  775 passed；前端 `npm test` 94 passed、`npm run build` 通过。
- 既有测试适配：候选求解前移后质量/估计闸在 selfcheck confirm 即抛
  （test_homography_sweep/intrinsics/grid_shapes/calibration_api 各处断言
  位置更新）；exclude 旁路开放到 selfcheck 阶段。

## 遗留问题 / 下一步

- **视觉与实机操作验证另行执行**（仿真/合成场景已全绿，真机抓放舞步的
  物理参数——预旋角、压深、settle 与真实吸附的适配待现场确认）。
- 方法二（3 样本分离视觉系 e 与工具系杯尖偏心 w，6 方程精确解）未实施，
  方案已留档任务二文档 §3.4。
- 方法三（免对心锚定：锚定帧像素差 → 扫点单应换算法兰系位移，触摸即测）
  未实施，与方法一可叠加。
- worktree `runtime_config/calibration/camera_model.json` 现存真机模型带
  e=(−3.06,+0.63)mm 偏移（2026-09-18 现场），只读验证参考未做——下次真机
  重标时自检会直接解出并消除。
