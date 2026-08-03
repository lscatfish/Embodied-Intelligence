# 2026-08-01 GUI 九点标定 anchor 校验链（issue #190）

> 对应 GitHub issue #190，分支 `feat/190-anchor-validation`。
> 诊断定案：#161/#181 皆因「在观察位直接 anchor」导致相机高度被当作物块顶面，恒等式合成下错误 anchor 也能低重投影误差"成功"标定。

## 背景与动机

九点标定流程要求：用户先用示教器把吸盘降到物块正上方，点击 anchor 记录物块世界坐标 F（z 即该层 anchor_z，约等于物块顶面），然后臂自动回观察位扫点。物块全程不动，F 的 xy 复用于全部点对。

#161/#181 暴露的隐患是：操作员未降臂，直接在观察位点击 anchor。此时 F.z = 观察位 z（约 0.15m），把相机高度误当块顶。由于扫点阶段采用平移恒等式合成 world = F + (P_obs − P_i)，xy 仍可正确合成，重投影误差也能很低，标定看似"成功"，但后续抓放按错误 anchor_z 计算 press 高度，成为撞机/抓空风险源。

#190 在 anchor 端点加**硬校验**，在 finish 端点加**质量门 warnings（不阻断）**，并把阈值暴露到 GUI 配置面板，形成可配置、可复核的校验链。

## 机制变化

### anchor 端点新增 z 硬校验（`calibration/homography_sweep.py`）

- `anchor()` 在 GETPOSE 后比较当前 z 与观察位 z：若 `obs.z - pose.z < anchor_min_drop_m`（默认 0.05m，即 50mm），抛 `HomographySessionError`，路由转 400。
- 错误提示明确指引："臂还在观察位附近……请先把臂移到物块正上方（z 至少比观察位低 50mm），再确认 anchor"。
- 拒绝时不推进状态机，会话停在 `anchor` 阶段，不移动机器人；操作员降臂后可重试。
- 拒绝记日志 action `homography_anchor_rejected`。

### finish 端点新增质量门 warnings（不阻断）

- `finish()` 求解保存前检查两项，产生 `warnings: list[str]` 并入响应（无警告为 `[]`）：
  1. `anchor_z` 距观察位 z 不足 `anchor_min_drop_m` → 警告"疑似在观察位做的 anchor，请复核层高度"。
  2. `confirmed` 点数 < `total_points × sweep_min_confirmed_ratio`（默认 0.67） → 警告"覆盖率偏低，建议复核采集点"。
- 警告不阻断保存，保留"可救场"空间；逐条记日志 action `homography_finish_warn`。

### 新配置项（`config.py`）

```python
anchor_min_drop_m: float = 0.05        # anchor 校验：当前 z 须比观察位 z 至少低该值（米）
sweep_min_confirmed_ratio: float = 0.67 # finish 质量门：confirmed 点占比低于该值时警告复核
```

- 两个字段均可通过 `.env` 配置。
- `AppConfig.to_groups()` 新增「标定」分组，把两项暴露给 GUI 配置面板。

### 前端文案与结果展示（`HomographyView.vue` + `locales/zh.json` + `en.json`）

- `homography.anchorPreconfirm` 弹窗文案强化：必须先把臂移到物块正上方（z 明显低于观察位，至少低 50mm），否则后端拒绝。
- `homography.hintAnchor` 阶段提示文案同步强化后端校验。
- finish 结果面板新增 `warnings` 列表展示，复用 `error-alert` 样式。
- `onHomoFinish` 收到 warnings 时 toast 弹出第一条警告。

## API 变化

- `POST /api/calibration/homography/anchor`
  - 新增 400：当前 z 未比观察位 z 低 `anchor_min_drop_m`。
  - 400 响应 `detail` 为可读提示字符串。
- `POST /api/calibration/homography/finish`
  - 响应新增 `warnings: list[str]` 字段。
  - 健康流程返回 `warnings: []`。

## 测试变化

- `tests/vision/test_calibration_api.py` 新增 `TestAnchorValidation`（4 个用例）：
  1. 观察位直接 anchor 被拒，会话停在 anchor 阶段，移臂重试通过。
  2. 降幅仅 30mm（< 50mm）被拒。
  3. finish 手动修正 anchor_z 贴近观察位 → 产生"疑似在观察位"警告（不阻断）。
  4. 9 点中 confirmed 5/9 → 产生"覆盖率偏低"警告，且不包含观察位警告。
- 既有夹具修正：
  - `test_calibration_api.py` 的 `calibration_app` 夹具暴露 `gui._robot_state`，供测试改当前位姿。
  - `test_homography_layers.py` 与 `test_review_fixes.py` 的 mock 机器人 anchor 位姿 z 从观察位 0.15m 改为 0.09m，通过 #190 校验。
- `test_full_calibration_flow` 断言健康流程 `warnings == []`。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/config.py` | 新增 `anchor_min_drop_m`、`sweep_min_confirmed_ratio`；`to_groups()` 加「标定」分组 |
| `src/embodied_agent/calibration/homography_sweep.py` | `anchor()` 加 z 硬校验与拒绝日志；`finish()` 加质量门 warnings |
| `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` | anchor 文案/提示弹窗强化；finish 结果面板展示 warnings；warnings 时 toast |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` | `anchorPreconfirm` / `hintAnchor` 文案更新 |
| `src/embodied_agent/gui/frontend/src/locales/en.json` | 同上英文文案 |
| `tests/vision/test_calibration_api.py` | 新增 `TestAnchorValidation` 4 用例；`calibration_app` 暴露 `gui._robot_state`；健康流程断言 `warnings == []` |
| `tests/vision/test_homography_layers.py` | mock 机器人 anchor 位姿 z 改为 0.09m |
| `tests/vision/test_review_fixes.py` | mock 机器人 anchor 位姿 z 改为 0.09m |
| `src/embodied_agent/gui/AGENTS.md` | 九点标定扫点契约追加 #190 anchor 校验与 finish warnings 说明 |
| `docs/devlog/2026-08/2026-08-01-anchor-validation.md` | 本日志 |

## 测试结果

- 标定相关测试 85 个通过（含新增 4 个 #190 用例）。
- 全量 pytest：`838 passed, 8 skipped`。

## 遗留 / 下一步

- [ ] z 校验是底线，已覆盖 #161/#181 根因；拍照检测色块在视野中心作为可选增强，当前未做，后续如需可再引入视觉二次确认。
