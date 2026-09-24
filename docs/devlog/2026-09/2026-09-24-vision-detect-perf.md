# 2026-09-24 视觉检测性能：镜面孔洞填充向量化 + 逐色并发扇出

## 起因

用户反馈两处"扫很久"：任务二中途全板多色扫描、颜色标定页点一次候选扫描。
离线在录制帧上量测后定位到单点热点，改动两处（语义不变 + 并发扇出）。

## 实测（帧 `data/real/00_20260924223005222962.jpeg`，3072×2048，32 逻辑核，OpenCV 5.0）

| 路径 | 改前 | 向量化后 | + 并发扇出 |
| --- | --- | --- | --- |
| 全板多色扫描 `detect_multi`（6 色）| 11.2s | 1.32s | **1.05s** |
| 标定页候选扫描 `find_candidates`（9 色并集，带观察位）| **22.4s** | 3.12s | **1.57s** |
| 单色管线·蓝 | 9.61s | 0.31s | — |
| 单色管线·其余五色 | 0.07~0.37s | 同 | — |

耗时构成（改前）：`imread` 24ms、共享预处理 8ms、**逐色管线 10.63s 其中蓝色 9.61s**。

## 根因：`_fill_specular_holes` 的逐域全图循环

原实现（ADR 0031 / issue #1918 引入）：

```python
count, labels = cv2.connectedComponents(holes)
for index in range(1, count):
    region = labels == index          # 全图 6.3M 像素布尔比较
    if eligible[region].mean() >= 0.6:  # + 全图布尔索引求均值
        filled[region] = 255            # + 全图布尔索引写回
```

代价随**孔洞个数**线性增长，每个洞 3 次全图像素操作。蓝色档案掩码实测 **3341 个孔洞**
⇒ 3341 × ~3ms ≈ 10s（同一帧其余五色只有 3~9 个洞 ⇒ 0.07~0.37s）。这也是日志里偶发
7.5~8.7s「找槽」离群值的来源（该帧该色恰好走空洞填充档）。

## 改动

1. **向量化**（`detector.py::_fill_specular_holes`）：`connectedComponentsWithStats` 取每域
   面积 → 一次 `np.bincount(labels.ravel(), weights=eligible.ravel())` 统计每域合格票 →
   `votes / areas >= 0.6` 一次性 `where` 回写。O(像素)，与孔洞数无关，语义逐位保持
   （`mean >= 0.6` ≡ `votes/area >= 0.6`，票数为整数精确和）。
2. **逐色并发扇出**（`detector.py::run_colors_concurrently`，全仓唯一实现）：色间无数据依赖、
   `_DETECT_MAX_WORKERS=6`（实测 4 路 0.73s / 6 路 0.67s / 8 路 0.72s），预处理结果在池内
   只读共享（**不重复加载/不重复预处理**——`imread` 仍一次、共享预处理仍一次）；
   `detect_all` 与 `find_candidates` 两处消费同一扇出实现。cv2 各算子释放 GIL，故线程池
   在「同一张图逐色跑」上是真并行（纯 cv2 inRange 4 路实测加速 2.19× 佐证）。

线程安全依据：`detector.py` 中唯一的 `self.X =` 赋值在 `__init__`，逐色管线及其 helper 全程只读、
无 `lru_cache`；档案对象在扇出前一次性解析，池内不触碰 `ColorProfileStore`。

## 验证

- **实帧等价**：`_fill_specular_holes` 新旧实现定点对比 30 组（含蓝色 3341 洞那组）**0 像素差异**；
- **并发等价**：三帧 × 6 色 `detect_all` 并发（6 路）vs 串行（1 路）**逐位一致**；
- 受影响测试 **68 项全过**（`test_detect_all_equivalence` / `test_opencv_detector_profile` /
  `test_detection_service` / `test_detect_colors` / `test_backend_color_profile`）；ruff 全仓通过。

## 遗留

- **蓝色掩码 3341 个孔洞**这件事本身可疑（同一帧其余五色只有 3~9 个）：蓝色档案范围可能
  偏松，把台面/阴影里的杂散像素收进了掩码。向量化对孔洞数已不敏感（安全），但掩码质量
  值得另查——它同时意味着蓝色的形状门在拦掉碎片，属"侥幸没出错"。
- 单次运行端到端收益：一轮任务里多色扫描 ~2 次、单色空洞档离群 ~2 次，实测约省
  **20s/轮**（221s → 约 200s）；标定点击 22.4s → 1.57s。
