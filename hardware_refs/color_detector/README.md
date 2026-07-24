# 颜色范围检测器

用于具身智能/精密装配竞赛：自动分析现场拍摄的色标板照片，输出图像上半部分 6 个颜色区域块（红、橙、黄、绿、蓝、紫）的 RGB 范围。

注意：由于色块后续可能更换，且对光照、相机角度高度敏感，本工具当前聚焦于区域块的检测，而非最终 RGB 范围的固化。

---

## 功能特性

- **批量处理**：将照片放入 `dataset/`，运行脚本即可一次性处理所有图片。
- **仅处理区域块**：分析图像上半部分的颜色区域块，不处理色方块。
- **基于图像本身**：以 HSV 色调 + 形态学为基础，不依赖 `GROUND_TRUTH`，不预设期望颜色，不做强制修正。
- **旋转框支持**：使用 `cv2.minAreaRect` + 多边形 mask，正确处理倾斜/旋转的色块（不再用轴对齐矩形拉伸）。
- **降采样**：大图自动降采样（长边 ≤ 1600）以加速处理。
- **英文可视化**：旋转框 + 英文标签（`cv2.putText` 不支持中文，故标签用英文）。
- **RGB 范围输出**：每张图生成一个 JSON 文件和一张可视化图；`summary.json` 汇总所有结果。

---

## 目录结构

```
color_detector/
├── color_range_detector.py   # 核心检测类
├── run_color_detection.py    # 批量处理入口
├── select_best_worst.py      # 结果筛选脚本：按曝光组选最好/最差
├── dataset/                   # 放置待处理照片
│   ├── 100k_81.jpg
│   ├── 120k_1.jpg
│   └── ...
├── results/                  # 输出目录
│   ├── 100k_81_colors.json
│   ├── 100k_81_result.jpg
│   ├── summary.json
│   └── selected/             # 每个曝光组的最好/最差结果
│       └── selection_report.json
└── README.md
```

---

## 依赖

- Python 3.8+
- OpenCV-Python
- NumPy

安装：

```bash
pip install opencv-python numpy
```

---

## 使用方法

1. 将照片放入 `dataset/`。
2. 在项目根目录运行：

```bash
python run_color_detection.py
```

3. `dataset/` 下所有 `.jpg/.jpeg/.png` 都会被处理，结果输出到 `results/`。

4. （可选）按曝光组筛选最好/最差结果：

```bash
python select_best_worst.py
```

---

## 输出说明

单张图输出：

- `results/<文件名>_colors.json`：区域块信息 + 6 色的 RGB 范围。
- `results/<文件名>_result.jpg`：带旋转框和英文标签的可视化图。

汇总输出：

- `results/summary.json`：所有图的尺寸、面积统计、RGB 范围、颜色顺序。

筛选输出：

- `results/selected/`：每个曝光组的最好和最差结果。
- `results/selected/selection_report.json`：筛选依据说明。

`color_ranges` 示例：

```json
{
  "red": {
    "rgb_min": [80, 12, 5],
    "rgb_max": [111, 43, 35],
    "rgb_mean": [94, 27, 19],
    "count": 4900
  }
}
```

`blobs` 中每个色块除保留轴对齐矩形 `x/y/w/h`（兼容用）外，还包含旋转矩形字段：`angle`、`rect_w`、`rect_h`（来自 `cv2.minAreaRect`）。

---

## 核心参数

在 `run_color_detection.py` 中可调（传给 `ColorRangeDetector`）：

- `area_tolerance`：区域块面积一致性容差（默认 `0.15`，即 ±15%）。
- `region_split_ratio`：仅处理图像上方该比例以上的部分作为区域块（默认 `2/3`）。
- `merge_distance`：同色相邻色块的合并距离阈值（默认 `50`）。
- `rgb_margin`：RGB 范围输出时额外加的余量（默认 `10`）。
- `morph_kernel`：形态学闭/开运算核大小（默认 `11`）。
- `max_long_edge`：降采样长边上限，`0` 表示不降采样（默认 `1600`）。
- `pure_erode_iters`：纯像素采样 mask 的腐蚀次数（默认 `3`）。

---

## 注意事项

- 照片应清晰无遮挡，上半部分需包含 6 个颜色区域块。
- `dataset/` 为空时，脚本会打印提示并退出，不产生输出。
- 大图（如 3072×2048）会自动降采样到长边 1600 再处理；JSON 中 `image_size` 记录的是降采样后的尺寸。
- 可视化标签为英文，因为 `cv2.putText` 不支持中文字符渲染。

---

