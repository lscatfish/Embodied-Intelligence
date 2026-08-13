# 2026-08-14 Pool 回归提速：detect_all + 结果文件缓存（issue #357，阶段 2/6）

## 修改文件

- `src/embodied_agent/vision/opencv/detector.py` — 提取 `_preprocess`/`_detect_pipeline` 私有辅助，新增 `detect_all`
- `src/embodied_agent/vision/AGENTS.md` — detector.py 条目同步 detect_all
- `tests/vision/test_detect_all_equivalence.py` — 新增等价性测试（5 例）
- `tests/vision/pool_cache.py` — 新增测试设施 PoolResultCache（不进 src）
- `tests/vision/test_pool_cache.py` — 新增缓存 helper 单元测试（7 例）
- `tests/vision/test_pool_regression.py` — 18 个 param 用例与 summary 改经缓存 + detect_all，断言逐条不变

## 新增/变更功能点

- **子步 1**：`ColorDetector.detect_all(img, colors, profiles)` 纯新增高阶方法。与颜色无关的预处理
  （可选洗白增强 + GaussianBlur + BGR2HSV）按"是否允许洗白增强"分两种形态，每种形态惰性各算一次，
  多色共享；各色跑与 `detect` 完全相同的后续管线。`detect()` 原签名原语义保留，输出逐位等价。
- **子步 2**：Pool 回归结果文件缓存 `.pytest_cache/pool_detection/<key>.json`。
  key = sha256(照片字节 + 档案 JSON 内容 + detector.py/color_profile.py/lighting.py 源文件 +
  cv2/numpy 版本)；临时文件 + 原子 rename（os.replace），xdist 多 worker 并发幂等；
  损坏/缺失即重算；EXPECTED 不进 key，断言每次照跑。缓存粒度为整张照片 6 色
  （detect_all 的计算单元即整张照片，按色拆 key 对"任一色缺失仍须整图重算"无意义——
  与 spec"每（照片×颜色）"字面粒度的偏离，功能性等价且更贴合 detect_all 语义）。

## 测试结果

- 等价性测试 5/5 通过（pack4 抽样 3 张含双检/遮挡 + 洗白默认阈值路径 + 混合档案形态，diff 全为空）
- detect 既有单测 28/28 无回归（test_detect_colors/test_opencv_detector_profile/test_opencv_colors/test_issue141_washed_colors）
- 缓存 helper 单元测试 7/7 通过（key 稳定、照片/档案/源码变化失效、原子写、损坏容错、同 key 不重复计算）
- pool 回归 19/19 通过：冷态整文件 18.29s、冷态单跑 summary 25.70s（基线 37.35s）；
  暖态 summary 0.04s、param 各 0.06~0.14s、整文件 2.38s
- 全量套件暖态：1430 passed, 2 skipped，墙钟 52.19s（基线 61.5s）。
  首轮全量出现 3 例高负载偶红（ai_live ×2 需 LM Studio 在线、replay e2e ×1），单跑均通过、
  重跑全绿，与本改动无关（本改动仅限 vision 检测器与 vision 测试，等价性已证逐位一致）
- ruff check / format 全仓库通过

## 遗留问题 / 下一步

- 套件墙钟 52s 的关键路径已移交 replay（test_out_of_view_recovery_both_sides 38.44s）与
  ai_live（LM Studio 并发）——分别属阶段 4/5/6 范畴
- gamma_robustness / replay CAPTURE 切换 detect_all：issue 标注 follow-up，本阶段未做
- 阶段 3（KWS 4 桶 module 级引擎）待开子 Issue
