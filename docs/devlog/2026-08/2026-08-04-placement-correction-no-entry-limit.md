# 2026-08-04 放置校正入库不再受 10mm/5° 异常线限制

## 本次修改的文件
- `src/embodied_agent/calibration/placement.py`：新增 `_jsonable` 证据规范化；`save_sample` 写后校验改为规范化载荷往返比对，修复证据内元组（`corners_px`）被 JSON 改写导致“写后校验失败”而无法落盘的问题。
- `src/embodied_agent/calibration/placement_session.py`：`confirm` 样本一律 `active=True`；预计全局平均预览始终包含当前修正；`set_sample_activation` 移除 `force` 门槛与 `forced` 写入。
- `src/embodied_agent/gui/api/placement_correction.py`：`SampleActivationRequest` 移除 `force` 字段。
- `src/embodied_agent/gui/frontend/src/api.js`、`PlacementCorrectionView.vue`、`locales/zh.json`、`locales/en.json`：移除“强制启用”交互与文案，新增“异常，已生效”状态，更新警告文案。
- `tests/agent/test_placement_correction.py`、`tests/gui/test_placement_correction_routes.py`：改写异常样本用例，新增元组证据往返用例。
- `docs/adr/0006-placement-correction-consensus.md`、`CONTEXT.md`、`docs/启动指南.md`、`src/embodied_agent/gui/AGENTS.md`：同步新语义。

## 新增/变更的功能点
- 10 mm/5° 异常线降级为纯警告：超限样本确认后直接入库、立即生效并纳入全局平均；`abnormal` 仅作元数据保留。
- 复用既有“启用/停用”机制，删除“强制启用”与二次确认；`forced` 字段仅兼容旧样本。
- 修复放置校正样本写后校验失败（元组证据 JSON 往返不一致）导致样本无法落盘的问题。
- 30 mm/15° 运动硬边界保持不变。

## 测试结果
- 放置校正单测/路由测试：17 passed。
- 全量测试：973 passed、8 skipped；`tests/speech/test_pc_service_http.py::test_health_not_ready` 失败为既有环境性失败（本机存在 KWS 模型使 keyword 检查返回 True，断言期望无模型时 False；本次改动未触碰 speech/）。

## 遗留问题或下一步计划
- 已存在的异常停用样本不自动迁移，保持原状态。
- 前端需 `npm run build` 后页面生效（dist 不入库）。
