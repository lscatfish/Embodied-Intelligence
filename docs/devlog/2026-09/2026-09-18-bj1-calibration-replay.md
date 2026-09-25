# 2026-09-18 BJ1 完整 homography + plane 标定回放 E2E（#1853）

## 功能点

- **e2e 共享件提升**（`trace_recorder.py`）：`TraceRecorder` 自 test_finals_assembly
  私有 `_RecordingLogger` 提升（entries 元组 `(module, action, data)` 结构不变 +
  `entries_with(action_substring)` 查询）；test_finals 改 import，既有断言零改动。
- **标定回放驱动**（`calibration_replay.py`）：`replay_bj1_calibration(rig,
  tmp_path, recorder)` 按 issue 定稿执行序整链回放——前置守卫（绿块在板上、
  runtime 点位齐）→ 模块 1 homography（goto bj1-tg-down-up 贴块顶记 anchor →
  locate 归中 → 三档 grid3x3×3=27 点扫点 → review finish 求解发布）→ 模拟操作员
  移块（紫→台面空位 (0.15,0.05)、绿→bj1-obj-up 正下方 (0.353,0.160)，SimWorld
  公开写入口）→ 模块 2 plane（bj1-tg 盘面触摸 → bj1-obj-up 块顶触摸 → 平面存档
  发布）；产物收敛 `CalibrationReplayResult`（两段指纹/点数/质量指标/三触摸值/
  anchor 实测 z）；两会话失败路径 cancel 后原样重抛。
- **测试**（`test_bj1_calibration_replay.py`）：bj1 rig + 四挡 FAST（只 speed_gear，
  不动 settle）+ vision_backend="opencv"/image_dir 对齐生产口径；断言 27 点
  confirmed、发布指纹 ≠ 合成基线、触摸数值带宽、终态指纹 = 平面档案并入后指纹、
  recorder 27 条扫点 + 移块留痕。
- **登记**：e2e AGENTS.md 文件词典（trace_recorder / calibration_replay / 新测试）。

## 实测发现（偏离计划，详见 #1853 交付报告）

1. **合成基线与示教姿态的结构性冲突**（首跑实测定位）：rig 启动合成模型以
   capture_home（FLANGE_DOWN）为 reference_pose，示教姿态相对它绕工具轴 ≈−90°
   ——locate 有模型路径的 transform/centered_capture_pose 在该姿态差下轴向错位，
   归中移错方向致复检拍照出视野（零检测会话错误）。修正：回放开场
   `store.discard()` 对齐「生产首次标定（无历史模型）」语义——locate 走无模型
   3 点粗定位 + 像素雅可比解归中（对任意安装转角正确）；标定链路检测均为纯像素
   （不碰模型解算），模块 1 发布后 store/backend 经订阅通知恢复。
2. **终态指纹语义**：plane 的 `update_plane_archives` 把平面档案并入重算指纹——
   store 终态指纹 = plane_fingerprint（模块 1 的 model_fingerprint 是平面缺省的
   中间态），断言按此修正（两指纹不等是发布链正常语义）。

## 测试结果

- `test_bj1_calibration_replay.py`：1 passed（实测墙钟 **29.8s**，预算 220s 充足：
  rig 冷启动 ~10s + locate 数拍 + 27 点扫点 + 档首步长实测 + plane 2 touch）。
- 关键实测数值：anchor 实测 z=0.0958（命令 0.0958，仿真示教位即理想接触位，
  自然误差 ≈0）；重投影 0.233px / 跨档一致性 0.256px（过质量闸）；盘面
  0.0663（=板厚 0.006+静止长 0.06 ✓）、块高 0.0295（anchor−盘面 ✓）、台面
  0.0608（块顶 0.0903−0.0295 ✓）；warnings 含畸变可辨识性闸触发（零畸变收缩，
  仿真渲染畸变小属生产语义）。
- test_finals 迁移回归：2 passed（TraceRecorder 零行为变化）。
- 全量 `uv run pytest tests/ -q`：**2816 passed, 17 skipped, 0 failed**（317.94s；
  skip 为既有环境在线性守卫）。

## 遗留问题

- trace_recorder 属 e2e 目录共享件，tests/AGENTS.md「共享 testkit」清单未登记
  （本批文件面白名单不含 tests/AGENTS.md），缺口已在交付报告列出待主代理裁决。
- #1851 下游解算消费（真实 reference_pose 下 validate_observation_pose 守卫解除）
  待后续批次验证。
