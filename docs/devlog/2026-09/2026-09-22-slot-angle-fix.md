# 2026-09-22 入槽扭转根因修复：放置 rz 用槽实测角（#1892，ADR 0029）

## 背景

issue #1892：22:26 成功轮六块入槽全部带 +3.0°~+4.1° 物理扭转（操作者目视 +
备份帧像素级实测，同帧相对测量链路免疫）。跨站/跨链排查（E1/E2 离线复跑生产
检测链）证明检测像素与相机模型均健康（同一印刷框跨站位解算差 0.02°），偏差
不在视觉链。

## 根因

放置法兰 yaw 按设计锁拍照位姿 rz（#648/#658，ADR 0022/0023），
`compose_raw_place_pose` 只取 `capture.rx/ry/rz`，`PickTarget.angle_deg`
（槽实测角）不参与合成——日志实锤 6 次放置 movel 姿态全同（航点固定 yaw）。
托盘摆角唯一通道（板 yaw + 学习 yaw）依赖补偿学习经验；零经验现场开局
`board_align_failed` 后通道静默为 0，任务照常执行 → +3° 全程无修正。
复检角度门此前仅叠放生效（service.py 旧 :878），入槽不查角 → 静默通过。

## 变更（fix/1892-slot-angle-bias 分支）

- `robot/placement/composition.py`：放置 rz = `nearest_square_alignment_rad(
  target.angle_deg, capture.rz)`（就近对正保留 ≤45° 行进性质；目标角 0 且航点
  yaw≡0 mod 90 时与旧行为逐位一致）；`PlacementCorrectionStack.board_yaw_deg`
  字段删除（槽角通道取代，叠加会双重修正；板 yaw 事实留补偿经验供守卫/传播）
- `vision/service.py`：`measure_block_on_surface` 新增 `reference_angle_deg`
  入槽角度门（块复检角 vs 槽建档角 wrap90 ≤2°）
- `motion/optical_centering.py`、`agent/tasks/assembly/sequence.py`：参数透传，
  入槽复检（动作 7）传 `tray.angle`
- `cli.py`：校正栈装配不再传 board_yaw_deg
- ADR 0029 落档；robot/vision/motion AGENTS.md 同步

## 测试

- 新增：放置 rz 槽角跟随/就近对正 ≤45°/零角兼容/学习 yaw 正交叠加 4 例
  （test_placement_composition.py）；入槽角度门通过与超门 2 例（含 +0.76° vs
  +2.98° 现场重现例，test_surface_service.py）
- 更新：补偿会话 fake 物理模型改「块随法兰刚性跟随」（旧锁 rz 世界口径逐位
  等价），各 yaw 期望按新口径平移（托盘框角常量消去：yaw_err = BLOCK+EXEC）
- 结果：全量 2860 passed + 12 skipped；e2e 32 passed。OptiX GPU 性能测试在
  xdist 并行下偶发失败，两仓单跑均通过（GPU 争用，与本次改动无关）

## 遗留

- 板 yaw 通道退役后，补偿会话的落槽前 yaw 守卫（tray.angle vs board_yaw）
  语义待评估是否改为对新基准；现场验证：换任务卡后跑一轮成功轮确认扭转归零
- 视觉检测角点光照敏感性（minAreaRect 对光照梯度残缺掩膜失真）调查期间
  暴露，未在本修复范围
