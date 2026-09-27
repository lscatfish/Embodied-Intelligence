# SPDX-License-Identifier: Apache-2.0
"""issue #192：VM 02 组 Gamma 照片视觉鲁棒性交叉测试回归。

02 组（tools/vm_smoke_server/data/smoke_images/testing-data/02，2026-07-31 真机九点
标定）照片经 VM 自带 Gamma 增强、饱和度被洗白，是 #182 低饱和洗白增强机制
（vision/opencv/lighting.py 的 boost_saturation_if_washed）针对的现场场景。本测试
对该组全部照片跑默认阈值检测管线（SearchPolicy.DEFAULT_ONLY，即洗白增强路径）：

- confirmed 点（source RED 8 张 + target GREEN 9 张）：必须检出，且检出中心与
  labels.json 标注真值的像素误差 ≤15px；再经各观察位落盘单应（homography_result.json）
  变换，世界坐标误差 ≤2mm。
- source 点 3 的 8 张 skipped 照片：历史 skipped 是**当时颜色档案失效**（打包复核：
  色块在场，质心约 (1396,1378)px），不是算法检不出——默认阈值策略必须全部检出，
  作为"档案失效≠缺块"的负样本回归（呼应 #129）。
- 交叉基线：同一检测器对 pack4_task2（tests/embodied_agent/data/pack4_task2）同色系的 12 张
  已知颜色照片（6 物块 + 6 托盘，任务序 橙→绿,绿→黄,红→紫,紫→红,黄→蓝,蓝→橙 由
  timeline.json 事件映射）做默认阈值检出基线。两组均为 VM Gamma 洗白图、均触发
  洗白增强，检出率均 100%——Gamma 洗白的影响被增强机制吸收。

数据集缺失时整体跳过（同 testing-data / pack4 系列测试约定）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")


_DATASET_DIR = (
    Path(__file__).resolve().parents[3] / "tools" / "vm_smoke_server" / "data" / "smoke_images" / "testing-data" / "02"
)

# 像素误差容差：实测最大 7.7px（confirmed 点），取 15px 留余量
_PIXEL_TOL = 15.0
# 世界坐标误差容差：实测最大 0.81mm（经落盘单应回代），取 2mm
_WORLD_TOL_MM = 2.0
# 点 3 skipped 照片复核质心（打包时独立 HSV 复核，见 02/README.md 已知缺失节）
_SKIPPED_CENTROID = (1396.0, 1378.0)
_SKIPPED_TOL = 30.0
