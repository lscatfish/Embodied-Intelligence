# 端到端装配联调与测试骨架（issue #409）

## 修改文件

- `tests_simulator/test_e2e_assembly.py`（新增）：装配闭环 + 任务卡拍照，2 项测试
- `tests_simulator/README.md`（新增）：测试骨架说明（fixture 起三件套、种子约定、运行命令、隔离原则）
- 未改 `src/` 任何文件（本票纯测试 + 测试文档）

## 跑通链路图

**真实对象（未改一行）被驱动的：**

- `RobotService`（pick_at / place_at / compute_pick_target / compute_place_target_for_tray）
  + `RobotClient`（全真 AUBO 协议）→ 仿真机械臂 TCP 服务端
- `VisionService`（find_tray / find_block / confirm_placed → measure_placement）
  + `OpenCVDetectBackend` + `DetectionService`/`ColorDetector`（HSV 检测）
  + `HomographyModel`（真实单应求解）+ `HomographyCatalog`（层目录存取）
- `VmClient`（CAPTURE 拍照）→ 仿真视觉 TCP 服务端（出真渲染图）

**测试侧仅编排，不做算法：** 每色 `find_tray → find_block → pick_at → place_at →
confirm_placed` 循环，与 `AssemblyStepExecutor` 的生产调用链同源；视觉解算坐标与
ground truth 偏差断言在 5mm 容差内。

**被省略的编排层（及理由）：**

- 完整 `AgentContext` / `AssemblyStepExecutor` / `MotionManager` / LLM 解析 / 语音播报 /
  `Workspace` 占用状态：这些是重依赖（大模型、语音、会话状态机），装配闭环不需要；
  按票面允许用「真实硬件服务对象 + 测试侧最小编排循环」代替，RobotService /
  VisionService / Homography / 检测数学全部用真的。
- Web 面板：装配无观察需求，其覆盖已在 `test_panel_app.py` / `test_sim_cli.py`。
- `tray_key` 补偿栈 provider 未注入：`compute_place_target_for_tray` 退化为零校正
  （`PlacementCorrectionStack()` 缺省），与真实无补偿配置行为一致。

**标定层生成方式（ground truth，非复刻生产数学）：**

- 方块/槽色块所在平面 3×3 网格世界点经 `VirtualCamera.project` 得像素，与基坐标 mm
  真值配对喂真实 `HomographyModel.calibrate`（重投影误差 ≈ 0）。
- 源区 `source_area_obs` 的 default 层：方块顶面平面 z=0.03，anchor_z=0.07。
- 目标区 `target_area_obs` 的 `tray_floor`（槽色块平面 z=0.0065）与 `tray_block_top`
  （槽内物块顶面平面 z=0.03）双层——补上 #406 遗留的 detect_trays 双用途层全链路。

**保真度/几何要点：**

- 拍照位统一移到目标正上方（源区逐块、目标区逐槽），避 #406 实测的「偏离光轴方块
  侧面色带破坏实心正方形约束」。
- 拍照高度 0.28m：视野半宽 ≈0.16m 覆盖托盘板（±0.13m），又把源区与目标区隔开——
  源区逐块拍照时最近方块到其同色槽心 0.195m > 视野半宽，同色槽不会被误当方块。
- 源区 anchor_z=0.07（方块顶面 0.03 + 弹簧静止长 0.06 − 压缩 0.02）：仿真 grip 需
  弹簧压缩 ≥ 密封量 0.01（与 #405 grip 用例 0.07 同款），这是标定层合法输入而非 src
  改动——生产 `RobotService.pick_at` 原样下降到该 anchor_z 完成密封。

## 测试结果

`uv run pytest tests_simulator/ -v`：**70 项全部通过**（含本票 2 项）。

- `test_assembly_six_blocks_into_matching_slots`（2.92s，<5s）：6 色装配闭环真跑通，
  最终 6 方块全部 `BlockState.IN_SLOT` 且 `slot_at` 颜色匹配（color_matched=True 的
  等价不变量）；每步视觉解算坐标与 ground truth 偏差 <5mm，confirm_placed 全部通过。
- `test_task_card_capture_non_empty`（0.07s）：cv2 现场生成任务卡小图（不依赖 data/），
  设 `TaskCard.image` 后 CAPTURE，与占位卡基线画面显著不同（拍到非空图）。

`uv run ruff check tests_simulator/` 全绿；`ruff format` 无改动。

## 遗留问题或下一步

- 装配闭环只覆盖「仿真世界内抓放正确性」，未覆盖完整 Agent 编排（LLM 解析/语音播报/
  会话状态机/占用保护）——这些在 `tests/` 主线已有既有覆盖，仿真侧无新增价值。
- `step_hz=2` 是为测试把插值步数压到最少（Windows asyncio 定时器开销），生产/演示仍
  走默认 `step_hz=20` 的平滑轨迹；该差异不影响到位位姿与抓放语义。
- 未发现 src 缺口。若后续要在仿真上跑**完整九点标定 sweep** 再装配，需注意仿真 grip
  的密封压缩语义（anchor_z 需含 ≥0.01 压缩）与真机 vacuum 吸附语义的差异，属集成方
  后续裁决范围，本票不涉及。
