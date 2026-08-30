# 2026-08-30 修复颜色标定采样 500（失效 reload_calibration 调用）

关联 issue：#1159

## 变更

- `src/embodied_agent/gui/api/color_calibration.py`：删除 `_reload_vision_calibration` 辅助函数（调用 #590 已从 `VisionService` 删除的 `reload_calibration`，采样/删样本必抛 `AttributeError` 500）；采样与删样本写盘后改为直接调 `detection.color_profiles.reload(waypoint)` 热更新（`ColorProfileStore.reload` 现有公开接口），不再绕 `gui.get_context()`。
- `tests/embodied_agent/vision/test_color_calib_api.py`：vision fake 移除 `reload_calibration=MagicMock()`（复刻已删除的生产接口导致该路径测试恒通过），fake 只保留 `VisionService` 真实公开接口；热更新路径由真实 `ColorProfileStore` 承接。

## 测试结果

- `tests/embodied_agent/vision/test_color_calib_api.py` + `tests/embodied_agent/gui/test_route_contract.py`：10 passed。
- ruff format / ruff check：通过。

## 备注

- 报错前 `store.add_sample` 已写盘，用户已采样本未丢失，修复后无需重采。
- REST 契约（路径/请求体/响应字段）无变化，前端无需同步。
