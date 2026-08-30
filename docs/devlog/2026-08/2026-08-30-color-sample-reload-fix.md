# 2026-08-30 修复颜色标定采样 500（失效 reload_calibration 调用）

关联 issue：#1159

## 变更

- `src/embodied_agent/gui/api/color_calibration.py`：删除 `_reload_vision_calibration` 辅助函数（调用 #590 已从 `VisionService` 删除的 `reload_calibration`，采样/删样本必抛 `AttributeError` 500）；采样与删样本写盘后改为直接调 `detection.color_profiles.reload(waypoint)` 热更新（`ColorProfileStore.reload` 现有公开接口），不再绕 `gui.get_context()`。
- `tests/embodied_agent/vision/test_color_calib_api.py`：vision fake 移除 `reload_calibration=MagicMock()`（复刻已删除的生产接口导致该路径测试恒通过），fake 只保留 `VisionService` 真实公开接口；热更新路径由真实 `ColorProfileStore` 承接。

## 同类问题全仓扫描（AST 机械比对）

- 扫描方式：全仓类成员提取（含仓内基类递归）后，比对所有 `ctx.<服务>.<方法>` 调用点（vision/robot/motion/speech/announcer/ai/workspace/evidence/stations/gui）、注入接缝（detection/color_profiles/camera_model_store/motion_hub）、vision 内部 `_backend`/`_detector` 接缝，以及 tests/ 下 `SimpleNamespace` fake 关键字与生产公开接口的差异。
- 结果：无第二处运行期崩坏；发现一处类型洞——`orchestrator.py:233` 运行期访问 `ctx.gui.motion_hub`（GuiServer 持有，功能正常），但 `GuiProtocol` 未声明该成员。
- 修复：`src/embodied_agent/agent/protocols.py` 的 `GuiProtocol` 补 `motion_hub: MotionControlHub` 声明（TYPE_CHECKING 引用，零运行时影响；GuiProtocol 仅作类型标注、无 isinstance 消费）。

## 测试结果

- `tests/embodied_agent/vision/test_color_calib_api.py` + `tests/embodied_agent/gui/test_route_contract.py`：10 passed。
- 补协议后回归：`tests/embodied_agent/agent` + `tests/embodied_agent/gui` + 颜色标定 API 共 741 passed。
- ruff format / ruff check：通过。

## 备注

- 报错前 `store.add_sample` 已写盘，用户已采样本未丢失，修复后无需重采。
- REST 契约（路径/请求体/响应字段）无变化，前端无需同步。
