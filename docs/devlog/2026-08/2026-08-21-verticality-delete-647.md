# 垂直度标定数据删除与压点撤销（issue #647）

## 背景

垂直度标定落盘后没有删除入口：操作工误操作/想重标时只能手工删 `correction.json` / `tool_tip.json`；尖点标定阶段压错压点只能推倒重来（至少要 3 个不同姿态）。本 issue 给会话服务与页面补上三个操作：撤销上一次压点、删除已落盘垂直度校正、删除已落盘工具尖点 t̄。

定稿方案要点：数据删除仅会话空闲（IDLE）/完成（COMPLETE）态可用（进行中 409），未标定时删除幂等不报错；删除同样走既有 `_on_change()` 失效链（指纹变化 → 相关补偿样本与经验作废）；`status_view()` 的 `calibrated`/`correction_angle_deg`/`tool_tip` 字段在缓存清空后自动反映 None，无需改动。

## 修改文件

- `src/embodied_agent/calibration/verticality_session.py`：`VerticalityCalibrationService` 新增 `tip_press_undo`（仅 `TIP_CALIBRATION` 阶段可用，空压点 400「没有可撤销的压点」，弹出末尾压点，日志记录剩余压点数）、`delete_stored_correction`（仅 `IDLE`/`COMPLETE` 阶段，`store.delete` + 清 `_cached_correction` + `_on_change()` + 日志「垂直度校正已删除」）、`delete_stored_tool_tip`（同守卫，`store.delete_tool_tip` + 清 `_cached_tool_tip` + `_on_change()` + 日志「工具尖点已删除」）；三方法均走 `_lock` / `@logged("verticality")` / `VerticalityCalibrationError` 惯例。
- `src/embodied_agent/gui/api/verticality.py`：新增 `POST /verticality/session/tip/undo` → `tip_press_undo`、`DELETE /verticality/correction` → `delete_stored_correction`、`DELETE /verticality/tool-tip` → `delete_stored_tool_tip`，错误转换沿用 `_raise(exc)`。
- `src/embodied_agent/gui/frontend/src/api.js`：新增 `verticalityTipUndo` / `verticalityDeleteCorrection` / `verticalityDeleteToolTip` 三方法，路径与后端严格一致。
- `src/embodied_agent/gui/frontend/src/views/VerticalityView.vue`：尖点标定阶段加「撤销上一次压点」按钮（`tip_press_count === 0` 禁用）；idle 已标定信息区加「删除垂直度校正」（`calibrated` 时）/「删除工具尖点」（`tool_tip` 非空时）两个危险色按钮，均二次 confirm 确认（文案说明删除后相关补偿样本与经验按指纹作废）；操作成功后沿用 `refresh` 返回的 status_view 刷新。
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json`：新增 `tipPressUndo`、`deleteCorrection`、`deleteCorrectionConfirm`、`deleteToolTip`、`deleteToolTipConfirm` 五键（中英）。
- `src/embodied_agent/gui/frontend/dist/`：重建入库（issue #631 规则）。
- `tests/embodied_agent/agent/test_verticality.py`：新增 `TestTipPressUndo`（正常弹出、空列表 400、非尖点阶段 409）与 `TestDeleteStoredData`（删除校正/t̄ 的落盘与缓存清空、status_view 自动反映、on_change 失效链、会话进行中 409、重复删除幂等、两缓存相互独立）。
- `tests/embodied_agent/gui/test_verticality_routes.py`：新增 REST 接缝测试（三个端点 200 路径 + 409/400 映射，fake 模式与 agent 侧会话测试一致）。
- `src/embodied_agent/gui/AGENTS.md`：垂直度 REST 契约段补充三个端点与前端按钮说明。

## 测试结果

- `pytest tests/embodied_agent/agent/test_verticality.py tests/embodied_agent/gui/test_verticality_routes.py`：40/40 通过。
- 前端 `npm test`：26/26 通过。
- `npm run build`：成功，dist 重建入库。
- 全量 `uv run pytest tests/ -x -q` 与 `ruff check/format` 见交付报告（全绿）。

## 遗留问题 / 下一步

- 删除垂直度校正/工具尖点目前只影响本页状态与失效链（指纹变化）；放置补偿页的「已作废」提示由各自页轮询状态刷新，不额外联动。
- 前端删除按钮仅放在 idle 已标定信息区（complete 阶段按「完成」回到 idle 后可删）；如现场反馈需要 complete 阶段也可删，可在 complete 段复用同一组按钮（后端已允许 COMPLETE 态删除）。
