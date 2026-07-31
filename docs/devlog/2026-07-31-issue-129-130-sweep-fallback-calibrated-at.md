# 2026-07-31 九点标定 sweep 两级降级 + calibrated_at 自动时间戳（issue #129 / #130）

> 对应 GitHub issue #129、#130，分支 `fix/129-130-calibration`。

## issue #129：sweep 档案空检无兜底，旧档案失效堵死默认退路

### 现场复盘与根因

1. **旧 RED 档案失效，8 次重扫全灭**：sweep 检测走 `PROFILE_THEN_DEFAULT`（issue #94 语义）——有档案时只用档案，无档案才回退默认阈值。档案**存在但已失效**（光照/样本变了）时，档案检测空检，而默认阈值这条本来可用的退路被策略堵死，导致同一观察位连续 8 次重扫全部失败，且没有任何"档案可能有问题"的提示。
2. **排障时样本采错颜色**：用户在颜色标定页重采样本排障时，把样本采到了 ORANGE——manifest 实证 10:32:31 的采样记录是 ORANGE，RED 档案自始至终没动。session 用的是 RED，重采的动作实际上没有修复任何东西，但界面上同样无任何提示。
3. **"状态不共享"是误归因**：下午补采 RED 档案后，对 8 张失败图做离线回放，全部成功检出——证明检测链路本身无 bug，先前的故障纯粹是"失效档案 + 无兜底 + 无提示"叠加，并非标定写盘与检测读取之间状态不共享。

### 修复方案（两级降级 + fallback 标记）

- `src/embodied_agent/gui/routes.py` `homography_sweep`：
  - OpenCV 模式第一级仍走 `PROFILE_THEN_DEFAULT`；
  - 档案存在但档案检测空检（`profile_status=="calibrated"` 且结果为空）时，自动用 `UNION` 策略（档案∪默认阈值并集）兜底重试一次；兜底命中则响应与日志的 `color_profile` 标记为 `"fallback"`，日志附"建议到颜色标定页检查颜色档案"。
  - 自动扫点循环与指定 `index` 手动重扫适用同一降级逻辑；兜底也空检才按原逻辑 `skipped`。
  - 设计权衡：九点标定有人工 review + 剔除兜底，召回优先的误检代价可控。
- 前端 `HomographyView.vue`：扫点状态区档案状态文案支持 `fallback`（`homography.profileFallback`）；兜底命中时弹出提示（`homography.fallbackHint`）：「档案未命中，已用兜底策略检出该点；档案可能失效或采错了颜色，请到颜色标定页检查颜色档案」——不掩盖档案仍不可信的事实。
- i18n：`locales/zh.json` / `en.json` 新增 `homography.profileFallback` / `homography.fallbackHint`。

## issue #130：calibrated_at 由模型层自动打时间戳

- `src/embodied_agent/vision/opencv/homography.py` `HomographyModel.calibrate()`：求解成功时自动 `_calibrated_at = datetime.now().isoformat()`，不再依赖路由层赋值——任何调用方（GUI finish / CLI / 测试）calibrate 成功即有时间戳。
- `save` 落盘 `calibrated_at` 键，`load` 往返保留；旧文件无此键时加载为空串。

## 测试结果

- 两级降级与 `calibrated_at`：`.venv/Scripts/python.exe -m pytest tests/vision/test_calibration_api.py tests/vision/test_homography_layers.py -q` 运行 42 项全部通过；其中 `tests/vision/test_calibration_api.py::TestHomographyCalibrationAPI::test_sweep_uses_color_profile_when_present` 复用 `calibration_app` fixture 的 `gui._test_store` 预置失配档案，覆盖：失配档案下 `PROFILE_THEN_DEFAULT` 空检、`UNION` 兜底命中标 `fallback`、兜底也空则 `skipped`、无档案直出 `default` 等路径；`tests/vision/test_homography_layers.py::test_calibrate_stamps_calibrated_at` 覆盖 calibrate 成功自动写入、save/load 往返保留。
- 前端 `npm run build` 通过（新增 i18n 文案入构建）。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `tests/vision/test_calibration_api.py` | `TestHomographyCalibrationAPI.test_sweep_uses_color_profile_when_present` 复用 `calibration_app` fixture 的 `gui._test_store` 预置失配档案；机制前置断言（失配档案下 `PROFILE_THEN_DEFAULT` 空检、`UNION` 检出）与 `pixel_xy` 断言已并入此处。 |
| `tests/vision/test_homography_layers.py` | 本 PR 新增的 `TestSweepProfileFallback` 类（含 `fallback_client` fixture）已整个删除，其机制断言已归并到 `test_calibration_api.py`；本文件本 PR 新增用例仅保留 `test_calibrate_stamps_calibrated_at`（issue #130）。 |

## 文档同步（本次提交）

- `docs/calibration/nine-point-calibration-guide.md`：sweep 步骤补充两级降级与 `fallback` 标记语义；`{layer}.json` 字段说明补充 `calibrated_at` 来源（issue #130）。
- `docs/design/03-vision.md`：`PROFILE_THEN_DEFAULT` 用途说明补 sweep 二级降级；档案状态取值补第三个值 `fallback` 及含义。

## 遗留 / 下一步

- [ ] 真机验证：构造失效档案场景，确认 sweep 兜底命中后前端提示与日志引导足以把用户带到颜色标定页重采。
