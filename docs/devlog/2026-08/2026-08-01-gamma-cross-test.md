# 2026-08-01 VM 02 组 Gamma 照片视觉鲁棒性交叉测试进回归（issue #192）

## 背景

issue #192（parent #168，goal.md 点名保留）：`tools/vm_smoke_server/data/smoke_images/testing-data/02`
是 2026-07-31 真机九点标定测试集，照片经 VM 自带 Gamma 增强、饱和度被洗白，正适合对
#182 落地的低饱和洗白增强机制（`src/embodied_agent/vision/opencv/lighting.py` 的
`boost_saturation_if_washed`，仅作用于默认阈值路径）做鲁棒性交叉测试。

## 数据集要点（02/README.md + manifest.json）

- `source_area_obs`（RED，网格 ±10mm）：8 张 confirmed + 点 3 的 8 张 skipped 尝试照片。
  点 3 历史 skipped 是**当时颜色档案失效**（打包独立 HSV 复核：色块在场，质心约
  (1396,1378)px），不是算法检不出。
- `target_area_obs`（GREEN，网格 ±40mm）：9 张 confirmed。
- 各观察位带 `labels.json`（像素/世界坐标真值）与 `homography_result.json`（当次落盘单应副本）。

## 交付内容

- `tests/vision/test_gamma_robustness.py`（新增，19 个用例）：
  - `TestConfirmedPointsDetection`：对 17 张 confirmed 照片跑 `DetectionService.detect`
    （`SearchPolicy.DEFAULT_ONLY`，即洗白增强路径），断言逐点检出、中心像素误差 ≤15px；
    检出中心经各观察位落盘单应 `cv2.perspectiveTransform` 回代，世界坐标误差 ≤2mm；
    并断言 02 组全部 25 张照片均被判定为洗白场景、触发 S 通道增强。
  - `TestSkippedNegativeSamples`：点 3 的 8 张 skipped 照片默认阈值必须全部检出 RED，
    中心与复核质心误差 ≤30px（"档案失效≠缺块"负样本回归，呼应 #129；既有
    `test_calibration_dataset.py` 只覆盖 attempt1，这里补齐全部 8 次尝试）。
  - `TestPack4CrossBaseline`：交叉基线。同一检测器对 pack4_task2 同色系 12 张已知颜色
    照片（6 物块 + 6 托盘，任务序 橙→绿,绿→黄,红→紫,紫→红,黄→蓝,蓝→橙；照片 ↔ 检测事件
    映射由 `timeline.json` 的 `capture_event_idx` 推出）做默认阈值检出，断言全部触发
    洗白增强且全部检出。

## 实测检测统计

| 数据集 | 照片数 | 检出率 | 像素误差 | 世界误差 | 触发增强 |
| --- | --- | --- | --- | --- | --- |
| 02 source confirmed（RED） | 8 | 8/8 | 3.7~7.7px | 0.46~0.81mm | 8/8 |
| 02 source 点 3 skipped（RED） | 8 | 8/8 | 1.1~1.8px（对复核质心） | — | 8/8 |
| 02 target confirmed（GREEN） | 9 | 9/9 | 0.4~6.1px | 0.03~0.34mm | 9/9 |
| pack4_task2 基线（6 色物块+托盘） | 12 | 12/12 | — | — | 12/12 |

## 交叉对比结论

pack4_task2 与 02 组同为 VM Gamma 洗白图（全部触发 `boost_saturation_if_washed` 的
p99(S)<150 判据），两组默认阈值检出率均 100%：02 组的满分检出不是单数据集特性，
Gamma 洗白对默认阈值检出的影响被洗白增强机制普适吸收。当时点 3 的 skipped 纯属
颜色档案失效（档案路径不做增强），与算法能力无关。

## 验证结果

- `pytest tests/vision/test_gamma_robustness.py`：19 passed（约 5.7s）。
- `pytest tests/vision/`：248 passed, 2 skipped。
- `pytest` 全量：853 passed, 8 skipped（68.8s）。
- `ruff check` / `ruff format` 通过。
