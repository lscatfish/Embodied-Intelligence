# 批次①补充设计 —— 视觉↔机器人边界必须在批次①一致改完

> 归档于执行协议 11.2。本文件记录批次①落地时发现的、原 spec 未覆盖的耦合与设计调整。

## 偏差：原 spec 的批次①/②切分在视觉↔机器人边界不可行

原 spec（`2026-07-28-vision-seam-tcp-probe-refactor.md` §4.7/§8）设想：批次①让视觉输出绝对坐标，但**任务对象暂用 `block.to_pick_pose(ctx.transform)`**、`transform` 暂留 `AgentContext`，批次②再把位姿合成移入 `RobotService`、移除 transform。

**问题**：`CoordinateTransform.compute_pick_target(vm_obj, pose)` 内部会调 `camera_to_robot(vm_obj.x, vm_obj.y, pose)` 把**相机系 mm** 变换到基坐标。若批次①已让 `VisionObject.x/y` 变成**绝对坐标米**，`to_pick_pose` 会对绝对坐标**再变换一次**（二次叠加 `camera_to_suction` + offset + capture_pose），产出错误位姿。即"视觉输出绝对坐标"与"to_pick_pose 仍用旧 compute_pick_target"在同一棵调用树里互斥，无法共存于一个正确状态。

## 调整：把机器人侧边界并入批次①

批次①一次性改完视觉↔机器人边界，达到自洽状态：

1. **`PickTarget` 数据契约**（`robot/pose.py`）：`PickTarget(x, y, z, angle_deg, capture_pose)` 纯数据，避免 `robot/service.py` 反向 import `vision/models.py`。`VisionObject.to_pick_target()/to_place_target()` 产出它（替代 `to_pick_pose/to_place_pose`）。
2. **`VisionObject` 携带绝对坐标**（米）+ angle（度，世界系逆时针正）+ `capture_pose`；删除 `world_frame`、`to_base`、`distance_to`（相机系语义失效）。
3. **`RobotService` 持有唯一 transform 实例**，`compute_pick_target(PickTarget)/compute_place_target(PickTarget)` 合成完整位姿（xy 取绝对坐标、z=work_z+offset_dz、pick 的 Rz=angle+dr、place 的 Rz=capture_pose.rz+dr、Rx/Ry 取 capture_pose）；`pick_at/place_at` 入参改 `PickTarget`。
4. **`CoordinateTransform` 瘦身**：保留 `camera_to_robot`（VM 适配器解算用）、`set_offset/offset`；`compute_pick/place_target` 迁出删除。
5. **`transform` 移出 `AgentContext`**：任务对象、`CalibrationService`、`orchestrator.apply_config`、`gui.server.get_transform_offset` 一律经 `RobotService`（`robot.set_transform_offset/transform_offset/compute_*_target`）。
6. **`VmDetectAdapter` 与 `RobotService` 共享同一 transform 实例**（cli.py 注入）：VM 适配器用 `camera_to_robot` 出绝对坐标，RobotService 用 offset 合成位姿。

## 影响面

- 批次②随之收窄：原 §10.1 的 transform 归属、pick/place 包办、PickTarget、删 to_pick_pose 等**已在批次①完成**；批次②仅余可能的清理与文档（`docs/design/04-robot.md` 等）。
- 单位归一（mm→米）在适配器边界一次性完成：`VisionService._base_xy` 简化为 `(obj.x, obj.y)`；消歧阈值 `DISAMBIGUATE_THRESHOLD_M=0.02` 不变（已是米）；`WorldState.placed_positions` 仍为米。

## 测试调整

- `tests/agent/test_robot_service.py`：pick/place 收 `PickTarget`、内部合成位姿（提前到批次①）。
- `tests/agent/test_calibration.py`：校核经 `robot.compute_*_target`/`robot.set_transform_offset`（提前到批次①）。
- `tests/agent/test_agent_flow.py`：任务对象不再引用 `ctx.transform`，改 `robot.pick_at(block.to_pick_target())`。
- 新增 mm→米边界专项单测（VM 适配器 camera_to_robot 解算、OpenCV 适配器 mm→m）。

## 已确认不变

- 业务目标零回归：任务一/任务二流程与播报不变。
- 探活复用业务连接、删 server 模式已在 `ea2bb54` 完成。

## 探活断连语义变更（对原设计 §4.1 的修正）

原设计 §4.1 写"探活失败不再 `_close()` 误断业务连接，半开由 send_raw 失败时自行处理"。
实现改为：**探活收发失败（超时/EOF/重置）即断开业务连接**（`net/tcp_line_client.py` probe）。

理由：Windows 上 TCP 半开常表现为 `readline` **超时**而非 EOF，超时抛在 `_transact_line` 的
`_close()` 之外；若探活不断开，`is_connected` 会假在线、状态条定格假绿。探活是廉价只读往返，
超时即说明连接可疑，断开后下次业务命令锁内惰性重连即可恢复——断开可疑连接是正确语义，
与批次④"独立连接 probe 误断健康业务连接"是两回事（那是健康连接被无关探活误伤）。

## review 子代理修复归档（基于赛事要求与 spec 审查）

review 结论"有条件通过"，已修复：
1. **必须**：`gui/server.py` `_run_precheck` 补每路隔离（`return_exceptions=True`），与看门狗一致。
2. **建议**：OpenCV `_latest_image` 统一为 `00_*.jpeg` 按名倒序（与 VmClient 选择器一致）。
3. **建议**：新增 `tests/vision/test_vm_adapter.py`（VmDetectAdapter 隔离单测：mm→米解算、
   angle 透传、多物体批量、capture_pose 传递、offset 热更新即时生效）。
4. **建议**：`average_detections` 从 `transform/coordinate.py` 迁往 `vision/models.py`
   （消除 transform→vision 横向依赖，transform 瘦身为纯解算工具）。
