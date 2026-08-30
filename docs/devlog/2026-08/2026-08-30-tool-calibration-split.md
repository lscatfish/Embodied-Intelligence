# 2026-08-30 issue #735：杯尖偏心双触拆出为独立工具标定模块

## 变更点

- **新子包 `src/embodied_agent/calibration/tool/`**（吸盘工具标定域，与 verticality 同级）：
  `math.py` = `solve_cup_eccentricity` 纯数学（自 `homography/cup_eccentricity.py` 平移，守卫不变）+ `ToolCalibrationStore`
  （落 `runtime_config/calibration/tool/cup_eccentricity.json`，`fingerprint()` 即时计算 sha256、文件缺省返回 None）；
  `session.py` = `ToolCalibrationService` + `TOOL_SEQUENCE=(CupTipDualTouchStep,)`（步骤 id `"tip"`，可选可跳过，
  skip = 发布 w=None 置零缺省）+ `ToolCalibrationError`。
- **公共原语 `src/embodied_agent/calibration/anchor.py`**：`record_anchor`（GETPOSE + z 校验 `anchor_min_drop_m`）+
  `AnchorRejectedError`；homography 与 tool 两会话 start 旁路共用（同一功能禁止重复实现）。
- **homography 序列缩为三步**：`HOMOGRAPHY_SEQUENCE=(LocateCenterStep, SweepStep, ReviewFinishStep)`——tip 步与
  会话内 jog 删除，发布不再带 `cup_eccentricity_xy`。
- **相机 store 读兼容**：`StoredCameraModel` 删 `cup_eccentricity_xy` 字段、`publish()` 删该参数；`load()` 保留
  双 sha 公式读兼容（含键旧文件可读、值忽略、无迁移）。删除时限见遗留。
- **失效链第三键**：`resolve_calibration_fingerprints(..., cup_eccentricity_fingerprint=...)` 产出
  `fingerprints["cup_eccentricity"]`，placement session / compensation session / placement migration 三处接线；
  cli 组合根建 `ToolCalibrationStore` 注入三处并建 `_on_tool_change` 闭包（holder 刷新 + placement_correction /
  placement_compensation 刷新）。
- **REST 与前端**：`/api/tool` 前缀路由组；统一 jog `POST /api/motion/jog {module:"tool"}`；
  `MOTION_MODULE_IDS` 增 `"tool"`、`MOTION_JOG_READY_MODULES` 为（debug/plane/placement/verticality/tool，
  homography 移除）；前端 `ToolCalibView.vue` + 路由 `/tool-calibration` + 导航「工具标定」，HomographyView 摘除 tip UI。

## 文档同步（本会话）

- `src/embodied_agent/calibration/AGENTS.md`：文件地图加 `tool/` 与 `anchor.py` 条目、homography 条目更新
  （三步序列、tip 已拆出）、失效链段落补第三键 `cup_eccentricity`。
- `src/embodied_agent/gui/AGENTS.md`：API 路由清单加 `/api/tool` 组；jog module 词表更新（homography 出、tool 进）；
  页面清单加 ToolCalibView（路由 `/tool-calibration`）。
- `src/embodied_agent/camera/AGENTS.md`：StoredCameraModel 字段表删 `cup_eccentricity_xy`；补读兼容说明 + 删除时限。
- `src/embodied_agent/robot/AGENTS.md`：motion hub 词表更新（homography 出 JOG_READY、tool 进）。
- 新增 `docs/adr/0028-tool-calibration-split.md`。
- `docs/任务二全流程与误差修正体系.md` §3.3：杯尖偏心的持久化与失效链段落更新为「独立 tool store + 指纹第三键
  cup_eccentricity」。
- `docs/calibration/correction-chain.md`：修正已删除文件路径引用与失效链绑定描述，补工具标定会话入口行。

## 测试结果（收口终态）

- `test_tool_session.py` 16 用例（含评审修回新增的失效链第三键闭环）+ `test_tool_routes.py` 6 用例 +
  `test_cup_eccentricity.py` 7 用例全绿。
- 受影响目录（calibration/camera/gui/agent/vision）收口验收：**1386 passed, 0 failed**。
- 全量 `pytest tests/`：分支失败集 = 基线 dbb1b28a 失败集（4 个 e2e @render_gpu 预存问题，
  已登记 issue #1157），本分支零回归；`ruff check/format` 470 文件零告警。
- 前端：`npm run build` 通过、Vitest 42/42 全绿（lit-B 收口）。
- 双轴评审（spec/standards）发现 6 项全部修回：testkit 收敛触摸合成（第三份拷贝）、gui/AGENTS.md
  签名同步、失效链第三键闭环测试、test_step_payload 登记 tool、2 处陈旧注释路径。

## 遗留

- 相机 store 双公式读兼容（`_KEY_ABSENT` 哨兵 + `load()`/`_content_sha256`）删除时限：现场相机模型文件全部经新版
  重发布（无 `cup_eccentricity_xy` 键）后双公式与 golden 含键用例同删，预计 2026 年秋季赛前复标后（ADR 0028 登记）。
