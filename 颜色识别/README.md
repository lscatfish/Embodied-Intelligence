# 颜色区域 RGB 范围检测器

用于具身智能/精密装配类比赛中，对现场拍摄的颜色标定板照片进行自动分析，输出画面上半部分 6 个颜色区域块（红、橙、黄、绿、蓝、紫）的 RGB 范围。

补充：考虑到颜色方块后期需要更换，并且目前的颜色方块极易受到光照、拍摄视角等影响，因此暂时本工具暂时不涉及颜色方块的RGB范围的确定。

---

## 功能

- **自动批量处理**：将照片放入 `test/` 文件夹，运行脚本即可一次性处理所有图片。
- **仅识别区域块**：只分析画面上半部分的颜色区域块，不处理颜色方块。
- **颜色仅由图像本身决定**：基于 HSV 色相与形态学检测，无 `GROUND_TRUTH`、无预定义期望颜色、无强制校正兜底。
- **输出 RGB 范围**：每张图片生成对应的颜色 JSON 文件和带框选标注的可视化结果图，并在 `summary.json` 中汇总所有图片结果。

---

## 目录结构

```
颜色识别/
├── color_range_detector.py   # 核心检测类
├── run_color_detection.py    # 批量运行入口
├── test/                     # 放置待处理照片
│   ├── 100k.jpg
│   ├── 110k.jpg
│   └── ...
├── results/                  # 输出结果
│   ├── 100k_colors.json
│   ├── 100k_result.jpg
│   └── summary.json
└── README.md
```

---

## 依赖

- Python 3.8+
- OpenCV-Python
- NumPy
- Pillow
- SciPy

安装方式：

```bash
pip install opencv-python numpy pillow scipy
```

---

## 使用方法

1. 将待处理照片复制到 `test/` 文件夹内。
2. 在项目根目录运行：

```bash
python run_color_detection.py
```

3. 脚本会自动处理 `test/` 下的所有 `.jpg/.jpeg/.png` 图片，并输出到 `results/`。

---

## 输出说明

单图输出文件：

- `results/<图片名>_colors.json`：该图片检测到的区域块信息及 6 种颜色的 RGB 范围。
- `results/<图片名>_result.jpg`：带中文标签和框选的可视化结果图。

汇总输出：

- `results/summary.json`：所有图片的尺寸、面积统计、RGB 范围和颜色顺序汇总。

`color_ranges` 示例：

```json
{
  "red": {
    "rgb_min": [80, 12, 5],
    "rgb_max": [111, 43, 35],
    "rgb_mean": [94, 27, 19],
    "count": 4900
  },
  ...
}
```

---

## 核心参数

`run_color_detection.py` 中可调整的检测参数：

- `area_tolerance`：区域块面积一致性容差（默认 `0.15`，即 ±15%）。
- `region_split_ratio`：仅处理画面上半部分的比例（默认 `2/3`）。
- `merge_distance`：合并同一颜色近距离 blob 的阈值（默认 `40`）。
- `rgb_margin`：输出 RGB 范围时的扩展边距（默认 `10`）。

---

## 注意事项

- 照片应清晰、无明显遮挡，6 个颜色区域块位于画面上半部分。
- 若 `test/` 文件夹为空，脚本会提示并退出，不会生成结果。
- 中文字体优先使用 Windows 系统字体；在 Linux/macOS 上需确保存在对应中文字体，否则脚本会报错。

---

